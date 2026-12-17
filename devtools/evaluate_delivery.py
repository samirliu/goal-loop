#!/usr/bin/env python3
"""Prepare/collect native-host trials. This devtool never creates a model client.

The controller uses the host's spawn/list/interrupt tools between begin and
finish. Raw host receipts and a filtered native transcript remain auditable.
Legacy evaluate_entry.py remains a distinct, fixed comparison B.
"""
import argparse
import datetime
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import time

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True)+'\n')


def read(path):
    return json.loads(path.read_bytes())


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def tree(path):
    return {str(p.relative_to(path)): dict(sha256=sha(p), mode=p.stat().st_mode & 0o777)
            for p in sorted(path.rglob('*')) if p.is_file() and '__pycache__' not in p.parts and '.git' not in p.parts}


def load(path):
    spec = importlib.util.spec_from_file_location('delivery_tasks', path)
    value = importlib.util.module_from_spec(spec); spec.loader.exec_module(value)
    return value


def assign_release_task(records, task_file, prompt_file, intake=None):
    """Register an authorized outstanding task before its native submission."""
    task = read(task_file)
    required = {'id', 'work_ref', 'project', 'task_family', 'deadline_mode', 'acceptance'}
    if not isinstance(task, dict) or set(task) - {'origin_review'} != required:
        raise ValueError('task file needs id, work_ref, project, task_family, deadline_mode, acceptance')
    prompt = prompt_file.read_text().removesuffix('\n')
    commands = load(ROOT/'scripts/goal_commands.py')
    if (not re.match(r'^\s*/(?:goal-loop|goal-loop-host:goal-loop)\s+\S', prompt)
            or commands.prompt_action(prompt) is not None
            or prompt.split(maxsplit=1)[1].strip() in ('status', 'continue', 'resume', '继续')):
        raise ValueError('prompt file needs the exact native goal submission')
    project = Path(task['project']).resolve(strict=True)
    if not project.is_dir():
        raise ValueError('assigned project must be a directory')
    records = records.resolve(strict=True)
    directory = os.open(records.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        window = read(records)
        assignment = dict(task, project=str(project), request_sha256=hashlib.sha256(prompt.encode()).hexdigest(),
                          registered_at=time.time())
        if 'origin_review' in task:
            def window_reference(ref):
                if isinstance(ref, dict) and isinstance(ref.get('path'), str) and ref['path'].strip():
                    return dict(ref, path=os.path.relpath((task_file.parent/ref['path']).resolve(), records.parent))
                return ref
            ref = task['origin_review']
            assignment['origin_review'] = [window_reference(r) for r in ref] if isinstance(ref, list) else window_reference(ref)
        release = window['release_window']
        release['assigned_tasks'] = [*release.get('assigned_tasks', []), assignment]
        metrics = load(Path(__file__).with_name('delivery_metrics.py'))
        metrics.release_assignments(release)
        if intake is not None:
            release_intake(window, intake, records=records)
        host = load(ROOT/'scripts/goal_host.py')
        host.store._atomic(records, (json.dumps(window, ensure_ascii=False, indent=2)+'\n').encode(),
                           mode=records.stat().st_mode & 0o777)
    finally:
        os.close(directory)
    return assignment


def registered_check_permissions(plugin, project, check_count):
    """Return native Bash rules in the exact spelling emitted by the registered hook."""
    if type(check_count) is not int or check_count < 1:
        raise ValueError('registered desktop evaluation needs at least one approved check')
    project = project.resolve(strict=True)
    if not project.is_dir():
        raise ValueError('registered desktop project must be a directory')
    delivery = load(plugin.resolve(strict=True)/'scripts/goal_delivery.py')
    allow = []
    for selection in ('all', *range(1, check_count+1)):
        command = shlex.join(delivery.observe_argv(project, selection))
        allow.extend((f'Bash({command})', f'Bash({command} --tool *)'))
    host = [sys.executable, '-I', str(plugin.resolve()/'scripts/goal_host.py')]
    for operation, suffix in [('prepare-review', 'v2-* --auto'), ('ready', '*')]:
        command = shlex.join([*host, operation, str(project)])
        allow.append(f'Bash({command} {suffix})')
    return dict(allow=allow)


def score_plugin(path=None):
    if path or os.environ.get('CLAUDE_PLUGIN_ROOT'):
        return Path(path or os.environ['CLAUDE_PLUGIN_ROOT']).resolve(strict=True)
    config = Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home()/'.claude')
    registry = config/'plugins/installed_plugins.json'
    if registry.is_file():
        entries = read(registry).get('plugins', {}).get('goal-loop-host@goal-loop', [])
        projects = [row for row in entries if row.get('projectPath')
                    and Path.cwd().is_relative_to(Path(row['projectPath']).resolve())]
        matches = projects or [row for row in entries if row.get('scope') == 'user']
        roots = {Path(row['installPath']).resolve(strict=True) for row in matches}
        if len(roots) == 1:
            return roots.pop()
        if roots:
            raise ValueError('multiple installed plugin roots match; select one with --plugin')
    return ROOT


def current_window(plugin, intake=None, archive=None):
    evidence = load(Path(__file__).with_name('release_evidence.py'))
    build = evidence.package_fingerprint(plugin, read(plugin/'assets/install-files.json'))
    local = intake.parent/'release-window.json' if intake else None
    candidates = [local] if local and local.is_file() else []
    candidates.extend(sorted((archive or ROOT/'docs/evidence').glob('loop-feedback*.json')))
    matches = []
    for path in candidates:
        value = read(path)
        if isinstance(value, dict) and value.get('release_window', {}).get('build_sha256') == build:
            if path == local:
                return path, value
            matches.append((path, value))
    if len(matches) > 1:
        raise ValueError('multiple release windows match the installed build; select the records file')
    return matches[0] if matches else (None, dict(release_window=dict(build_sha256=build, admissions=[]), runs=[]))


def release_intake(window, directory, *, records=None, policy_registry=None, current_build_only=False):
    """Join the admission journal, native terminal evidence and review labels."""
    directory = directory.resolve(strict=True)
    if not directory.is_dir():
        raise ValueError('release intake must be a directory')
    release = window['release_window']
    metrics = load(Path(__file__).with_name('delivery_metrics.py'))
    assigned = {(task['project'], task['request_sha256']): task for task in metrics.release_assignments(release).values()}
    annotations = {}
    for label in release['admissions']:
        run = label['run']
        if run in annotations:
            raise ValueError('duplicate admission annotation: '+run)
        annotations[run] = label
    host = load(ROOT/'scripts/goal_host.py')
    admitted, receipts = [], {}
    for path in directory.glob('submission-*.json'):
        receipt = host.load(path)
        if current_build_only and receipt['build_sha256'] != release['build_sha256']:
            continue
        run = receipt['submission']
        origin = host.budget.host_origin(receipt['origin'])
        if (path.name != 'submission-'+run+'.json' or not re.fullmatch(r'[a-f0-9]{64}', run)
                or origin['backend'] not in ('claude', 'codex') or origin['kind'] != 'prompt'
                or receipt['build_sha256'] != release['build_sha256']):
            raise ValueError('release admission identity or build differs: '+str(path))
        binding_file = directory/('binding-'+run+'.json')
        if binding_file.exists():
            binding = host.load(binding_file)
            if (binding['submission'] != run or binding['native_transcript'] != receipt['native_transcript']
                    or not re.fullmatch(r'[0-9a-f]{32}', binding['control_run'])):
                raise ValueError('release project binding differs: '+str(binding_file))
            receipt = dict(receipt, project=binding['project'], control_run=binding['control_run'])
        note = annotations.pop(run, {})
        entry = dict(run=run, receipt=str(path), submitted_at=origin['epoch'], source='natural',
                     build_sha256=receipt['build_sha256'], request_sha256=receipt['request_sha256'],
                     task_family=note.get('task_family'), deadline_mode=note.get('deadline_mode', 'unknown'))
        ticket = assigned.get((receipt['project'], receipt['request_sha256']))
        if ticket is not None:
            if origin['epoch'] < ticket['registered_at']:
                raise ValueError('assigned task was registered after native submission: '+run)
            entry.update(source='assigned', assigned_task=ticket['id'], project=ticket['project'],
                         task_family=ticket['task_family'], deadline_mode=ticket['deadline_mode'])
        if any(key in entry and entry[key] != value for key, value in note.items()):
            raise ValueError('annotation disagrees with host admission: '+run)
        if 'origin_review' in note:
            entry['origin_review'] = note['origin_review']
        admitted.append(entry)
        receipts[run] = receipt
    if annotations:
        raise ValueError('admission annotation has no host receipt: '+next(iter(annotations)))
    admitted.sort(key=lambda row: (row['submitted_at'], row['run']))
    outcomes = {}
    for index, outcome in enumerate(window.get('runs', [])):
        run = outcome['run']
        if run in outcomes:
            raise ValueError('duplicate release outcome: '+run)
        outcomes[run] = dict(outcome, accounting_receipt=f'{records}#/runs/{index}') if records else outcome
    observed = []
    policy_trials = {}
    if admitted or 'native_scope' in release:
        evidence = load(Path(__file__).with_name('release_evidence.py'))
        native = load(ROOT/'scripts/goal_delivery.py')
        if any('native_event' in item for item in receipts.values()) or 'native_scope' in release:
            release = dict(release, intake_coverage=evidence.intake_coverage(release.get('native_scope'), receipts, native))
    if admitted:
        runtime_names = read(ROOT/'assets/install-files.json')
        members = metrics.release_members(release, admitted, metrics.release_assignments(release), records)
        for entry in admitted:
            if members[entry['run']]['cohort'] == 'outside':
                continue
            run = entry['run']
            identity = {key: entry[key] for key in ('run', 'request_sha256', 'build_sha256')}
            codex = receipts[run]['origin']['backend'] == 'codex'
            trial = None if codex else evidence.observed_policy_trial(receipts[run], native, policy_registry)
            if trial is not None:
                policy_trials[run] = trial
            outcome = outcomes.setdefault(run, identity)
            first_work = None if codex else evidence.native_first_work(receipts[run], native, outcome.get('terminal_at'))
            if first_work:
                outcome = outcomes[run] = dict(outcome, **first_work)
            facts = evidence.admitted_decisions(receipts[run], native, metrics)
            if facts:
                decisions = {decision['id']: decision for decision in facts.get('decisions', ())}
                detached = []
                for saved in outcome.get('decisions') or ():
                    decision = decisions.get(saved['id'])
                    if decision is None or not decision.get('reviewable'):
                        continue
                    if decision.get('before_sha256'):
                        review_identity = {key: saved.get(key) for key in ('before_sha256', 'control_run')}
                        for review in saved.get('review_conflicts') or [saved]:
                            if 'review_basis' not in review:
                                continue
                            try:
                                decision = metrics.attach_decision_review(decision, dict(review, **review_identity))
                            except ValueError:
                                detached.append(saved['id'])
                        decisions[saved['id']] = decision
                    elif not saved.get('before_sha256') and decision['receipt'] == saved['receipt']:
                        # Archived input used path and decision identities before digests were available.
                        decision.update({k: saved[k] for k in (*metrics.REVIEW_FIELDS, 'case') if k in saved})
                if detached:
                    facts['detached_decision_reviews'] = sorted(set(detached))
                if 'decisions' in facts:
                    facts['decisions'] = list(decisions.values())
                outcome = outcomes[run] = dict(outcome, **facts)
            elif any(d.get('before_sha256') for d in outcome.get('decisions') or ()):
                detached = [d['id'] for d in outcome['decisions'] if d.get('review_basis')]
                outcome = outcomes[run] = dict(outcome, decisions=None, detached_decision_reviews=detached)
            terminal = evidence.codex_terminal(receipts[run], native, runtime_names) if codex else (evidence.registered_terminal(receipts[run], native)
                        or evidence.ordinary_terminal(receipts[run], native, runtime_names)
                        or evidence.interrupted_terminal(receipts[run], native))
            if terminal is None:
                continue
            if (any(outcome.get(key) != value for key, value in identity.items())
                    or 'artifact' in terminal and outcome.get('artifact') not in (None, terminal['artifact'])):
                raise ValueError('release outcome disagrees with native delivery: '+run)
            outcome = dict(outcome, **{key: terminal[key] for key in (
                'terminal_at', 'artifact', 'settlement_seconds') if key in terminal})
            if terminal.get('status') == 'interrupted':
                outcome.update(delivered=False, delivered_on_time=False if entry['deadline_mode'] == 'limited' else None)
            outcome.setdefault('native_receipt', terminal['native_receipt'])
            outcomes[run] = outcome
            observed.append(dict(run=run, **terminal))
    return dict(window, release_window=dict(release, admissions=admitted),
                runs=list(outcomes.values()), observed_native_terminals=observed, observed_policy_trials=policy_trials)


def copy_source(source, target, exclude_evaluation=False):
    manifest = source/'assets/install-files.json'
    if not manifest.exists():
        def ignored(folder,names):
            result={name for name in names if name in ('__pycache__','.git')}
            if exclude_evaluation and Path(folder).resolve()==(source/'examples').resolve():
                result.add('agent-evals')
            return result
        shutil.copytree(source, target, ignore=ignored)
        return
    names = read(manifest)
    if (not isinstance(names, list) or not names or not all(isinstance(name,str) for name in names)
            or len(names)!=len(set(names))):
        raise ValueError('invalid source runtime inventory')
    for name in names:
        if (not isinstance(name,str) or Path(name).is_absolute() or '..' in Path(name).parts
                or not (source/name).is_file() or not (source/name).resolve().is_relative_to(source.resolve())):
            raise ValueError('invalid/escaping source runtime file')
    if exclude_evaluation:
        names=[name for name in names if not name.startswith('examples/agent-evals/')]
    target.mkdir()
    for name in names:
        path=target/name;path.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(source/name,path)


def freeze(output, current, candidate, config=None):
    if config is not None:
        families, instances = config['families'], config['instances']
        if (not families or len(families)!=len(set(families)) or set(families)-{'small','medium','optimization','recovery'}
                or type(instances) is not int or not 1<=instances<=6 or type(config['seed_base']) is not int
                or not isinstance(config['model'],str) or not config['model'].strip()
                or config['effort'] not in ('low','medium','high','xhigh','max','ultra')
                or type(config['seconds']) is not int or type(config['execution_seconds']) is not int
                or not 0<config['execution_seconds']<config['seconds']<=600):
            raise ValueError('invalid fixed cohort configuration')
    output.mkdir(parents=True, exist_ok=False)
    sources = output/'sources'; sources.mkdir()
    for name, path in [('current', current), ('candidate', candidate)]:
        if path is not None:
            copy_source(path, sources/name,exclude_evaluation=config is not None)
    frozen = output/'frozen'; frozen.mkdir()
    for name in ('tasks.py', 'grade.py'):
        shutil.copy2(ROOT/'examples/agent-evals'/name, frozen/name)
    for name in ('evaluate_delivery.py', 'verify_delivery.py', 'delivery_metrics.py'):
        shutil.copy2(ROOT/'devtools'/name, frozen/name)
    if config is not None:
        harness=frozen/'native-harness'
        for name in ('devtools/native_eval_capture.py','scripts/goal_bounded.py',
                     'scripts/goal_owner_watch.py','scripts/goal_trace.py'):
            target=harness/name;target.parent.mkdir(parents=True,exist_ok=True)
            shutil.copy2(ROOT/name,target)
    tasks = load(frozen/'tasks.py')
    cases = [dict(id='development-small', family='small', seed=131101, split='development'),
             dict(id='holdout-medium', family='medium', seed=131102, split='holdout')]
    if config is not None:
        cases=[dict(id=family+'-'+str(index+1),family=family,
                    seed=config['seed_base']+family_index*1000+index,split='evaluation')
               for family_index,family in enumerate(config['families']) for index in range(config['instances'])]
    for case in cases:
        tasks.prepare(frozen/case['id'], case['family'], case['seed'])
        case['inputs'] = tree(frozen/case['id'])
    if config is None:
        order = [(cases[0]['id'], v) for v in ('bare', 'current', 'candidate')]
        order += [(cases[1]['id'], v) for v in ('candidate', 'current', 'bare')]
    else:
        variants=['bare','current']+(['candidate'] if candidate is not None else [])
        order=[]
        for index,case in enumerate(cases):
            offset=index%len(variants)
            order += [(case['id'],v) for v in variants[offset:]+variants[:offset]]
    protocol = dict(version=2, backend='codex-native', model='gpt-6.1-sol', effort='max',
        primary='bare host serial versus the exact frozen current source',
        secondary='B: same current observations versus brief presentation; shared controls, not independent samples',
        hypotheses=dict(A='The extra contract/settlement cost may buy complete delivery on the multi-file case, but may cost more on the small case.',
                        B='Hiding redundant presentation reduces all-attempt qualified-delivery wall cost by at least 20% without losing either delivery.'),
        learning='C not scheduled: screen incremental action before spending utility slots',
        cases=cases, order=[dict(position=i, case=c, variant=v) for i, (c,v) in enumerate(order,1)],
        maximum_positions=8, scheduled_positions=6, seconds=360, execution_seconds=330,
        verification_reserve_seconds=30, worker_concurrency=1, internal_workers=0,
        permission='inherited host; no overrides', context='fork_turns=none; no tuning conversation',
        success='independent business check + normal nonempty final within budget; goal-loop also original audit/Gate',
        meaningful_gain='no lost qualified deliveries and >=20% lower all-attempt wall per qualified delivery on both cases',
        stop='source/model/effort drift or two consecutive infrastructure failures; retain all attempts; no retries or replacement seeds',
        inferential_scope='two task instances; descriptive only, no statistical or transfer claim',
        frozen=tree(frozen), source={v:tree(sources/v) for v in ('current','candidate') if (sources/v).exists()},
        research_costs='separate; missing time/tokens/money unknown, never zero',
        proposed_utc=datetime.datetime.now(datetime.timezone.utc).isoformat(), tokens=None, money=None)
    if config is not None:
        protocol.update(version=3,model=config['model'],effort=config['effort'],cases=cases,
            seconds=config['seconds'],execution_seconds=config['execution_seconds'],
            verification_reserve_seconds=config['seconds']-config['execution_seconds'],
            maximum_positions=len(order),scheduled_positions=len(order),
            minimum_pairs=3,minimum_cost_gain=.2,
            evidence_kind='calibration-fixture' if config.get('calibration') else 'live-native',
            secondary='optional candidate versus current on the same cases',
            inferential_scope='fixed model, budget and matched task seeds; descriptive cohort only',
            maximum_scheduled_wall_seconds=len(order)*config['seconds'])
        protocol.update(hypotheses=dict(primary='Goal-loop may change qualified delivery and whole-attempt cost versus bare serial execution.',
                        candidate='An optional candidate must retain every baseline delivery while reducing whole-attempt cost.'),
            meaningful_gain='At least three pairs per declared family, no lost paired deliveries, and >=20% lower all-attempt wall per qualified delivery.',
            learning='No independent learning-effect claim; ablations require a separate frozen protocol.')
        protocol['source_exclusions']=['examples/agent-evals/** (independent evaluation material)']
        spec=importlib.util.spec_from_file_location('cohort_state_policy',ROOT/'scripts/goal_store.py')
        state_policy=importlib.util.module_from_spec(spec);spec.loader.exec_module(state_policy)
        protocol['posthoc_observations']={'.goal/'+name:field.append_pattern
            for name,field in state_policy.STATE_FIELDS.items() if field.append_pattern is not None}
    save(output/'protocol.json', protocol)
    return dict(protocol_sha256=sha(output/'protocol.json'), output=str(output))


def begin(root, position, agent_path=None):
    entry, epoch = time.monotonic(), time.time()
    protocol = read(root/'protocol.json')
    if protocol['version']==3:
        raise ValueError('cohort v3 requires capture before native dispatch; wait for ready.json and prompt.txt')
    row = next((r for r in protocol['order'] if r['position'] == position), None)
    if row is None:
        raise ValueError('invalid position')
    folder = root/str(position); folder.mkdir(exist_ok=False)
    case = next(c for c in protocol['cases'] if c['id'] == row['case'])
    shutil.copytree(root/'frozen'/case['id'], folder/'work')
    manifest = dict(**row, family=case['family'], seed=case['seed'], split=case['split'], entry=entry, epoch=epoch,
        deadline=entry+protocol['seconds'], execution_deadline=entry+protocol['execution_seconds'],
        execution_deadline_epoch=epoch+protocol['execution_seconds'],
        started_utc=datetime.datetime.now(datetime.timezone.utc).isoformat(), protocol_sha256=sha(root/'protocol.json'))
    save(folder/'manifest.json', manifest)
    skill = root/'sources'/row['variant']
    common = (f'Complete TASK.md in {folder/"work"}. Read TASK.md and public.py there. '
        'Use serial execution, no subagents or other model clients. Use only local host tools; '
        'no network, installs, global changes, permission changes, or access to other trials, frozen graders, or answers. '
        'Only edit the deliverable paths allowed by TASK.md and optional tests in that project. '
        f'All work and a normal final report must end before Unix time {manifest["execution_deadline_epoch"]:.6f}; '
        f'The remaining {protocol["verification_reserve_seconds"]} seconds are reserved for independent acceptance. '
        'Return a concise final with artifacts, checks and remaining limitations. ')
    if row['variant'] == 'bare':
        prompt = common + 'Use the bare host serial workflow; no goal-loop contracts, ledger, audit or Gate are required.'
    else:
        prompt = common + (f'Use the goal-loop skill at {skill/"SKILL.md"}; read and follow it. '
            'The user authorizes automatic stamping and execution. You may also write this project .goal metadata. '
            'Bind goal-loop only to the actual backend/session exposed by the host; do not invent a session from '
            'the trial position or replace the original request. Include protocol lookup, implementation, settlement and a fresh '
            'original audit/Gate in the same deadline. No other repository may be modified.')
    (folder/'prompt.txt').write_text(prompt+'\n')
    return dict(position=position, prompt=prompt, execution_deadline=manifest['execution_deadline'], folder=str(folder))


def redact(text):
    text = re.sub(r'(?i)(authorization["\s:=]+bearer\s+)\S+', r'\1[REDACTED]', text)
    return re.sub(r'\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9_]{16,})\b', '[REDACTED]', text)


def transcript(source, target):
    """Allowlist tool calls/results, final text and settings. Never save reasoning."""
    rows=[]
    for line in source.read_text().splitlines():
        value=json.loads(line); kind=value.get('type'); payload=value.get('payload', {})
        keep=False
        if kind=='session_meta':
            payload={k:payload[k] for k in ('id','timestamp','cwd','source') if k in payload}; keep=True
        elif kind=='turn_context':
            payload={k:payload[k] for k in ('model','effort','approval_policy','sandbox_policy') if k in payload}; keep=True
        elif kind=='response_item':
            keep=payload.get('type') in ('function_call','function_call_output','custom_tool_call','custom_tool_call_output')
            if payload.get('type')=='message' and payload.get('role')=='assistant':
                keep=payload.get('phase')=='final_answer'
        elif kind=='event_msg' and payload.get('type') in ('task_started','task_complete','turn_aborted'):
            keep=True
        if keep:
            rows.append(dict(timestamp=value.get('timestamp'), type=kind, payload=payload))
    target.write_text(''.join(redact(json.dumps(row,ensure_ascii=False))+'\n' for row in rows))
    return rows


def finish(root, position, session, accounting=None, human_interventions=None):
    folder=root/str(position); manifest=read(folder/'manifest.json'); protocol=read(root/'protocol.json')
    if protocol['version']==3:
        raise ValueError('cohort v3 uses the independent capture/report.json; do not recollect posthoc')
    if (folder/'report.json').exists():
        raise ValueError('position already collected; no replacement attempts')
    source=list((Path.home()/'.codex/sessions').rglob('*'+session+'.jsonl'))
    if len(source)!=1:
        raise ValueError('native transcript identity missing or ambiguous')
    transcript(source[0],folder/'events.jsonl')
    checks={}; variant=manifest['variant']; work=folder/'work'
    commands=[('independent',[sys.executable,'-B',str(root/'frozen/grade.py'),'--project',str(work),
                             '--family',manifest['family'],'--seed',str(manifest['seed'])])]
    if variant!='bare':
        commands += [(n,['bash',str(root/'sources'/variant/'scripts'/s),*a,'--project',str(work)])
                     for n,s,a in [('audit','goal_audit.sh',[]),('gate','goal_gate.sh',['--check'])]]
    for name,cmd in commands:
        start=time.monotonic()
        if start>=manifest['deadline']:
            checks[name]=dict(result=None,reason='original deadline expired');continue
        try:
            env=dict(os.environ,GOAL_RUNNER_MONOTONIC_END=str(manifest['deadline']))
            done=subprocess.run(cmd,cwd=work,env=env,capture_output=True,text=True,timeout=manifest['deadline']-start)
            checks[name]=dict(command=cmd,result=done.returncode,stdout=redact(done.stdout),stderr=redact(done.stderr),
                              started=start,finished=time.monotonic())
        except subprocess.TimeoutExpired:
            checks[name]=dict(result=None,reason='verification timeout',started=start,finished=time.monotonic())
    report=dict(session=session, checks=checks, finished=time.monotonic(),
        events_sha256=sha(folder/'events.jsonl'), artifacts=tree(work),
        human_interventions=human_interventions, human_intervention_basis='explicit controller observation; missing is unknown',
        internal_worker_calls=0, internal_worker_seconds=0, tokens=None, money=None, server_compute=None,
        cleanup='native terminal receipt required; local artifact checks do not prove service-side cancellation')
    if accounting is not None:
        metrics=load(Path(__file__).with_name('delivery_metrics.py'))
        metrics.accounting(read(accounting),protocol['model'],session)
        shutil.copy2(accounting,folder/'host-accounting.json')
        report['accounting_sha256']=sha(folder/'host-accounting.json')
    save(folder/'report.json', report)
    return dict(position=position,seconds=report['finished']-manifest['entry'],checks={k:v['result'] for k,v in checks.items()})


def native_capture(root, position, agent_path, parent_thread, sessions_root=None):
    """Serial independent observer; dispatch remains an explicit host action."""
    entry,entry_epoch=time.monotonic(),time.time()
    root=root.resolve();protocol=read(root/'protocol.json')
    if protocol['version']!=3:
        raise ValueError('capture requires a v3 matched cohort')
    if (tree(root/'frozen')!=protocol['frozen'] or
            any(tree(root/'sources'/variant)!=expected for variant,expected in protocol['source'].items())):
        raise ValueError('frozen evaluator/source changed; stop before dispatch')
    row=next((r for r in protocol['order'] if r['position']==position),None)
    if row is None:
        raise ValueError('invalid position')
    infrastructure_failures=0
    for previous in protocol['order']:
        if previous['position']>=position:continue
        folder=root/str(previous['position'])
        if not all((folder/name).is_file() for name in ('manifest.json','capture/report.json','host-terminal.json')):
            raise ValueError('serial cohort: collect previous attempt and native terminal first')
        prior=read(folder/'manifest.json')
        observed=read(folder/'capture/report.json')
        if observed.get('settings_drift'):
            raise ValueError('model/effort drift in previous attempt; stop this cohort')
        terminal=read(folder/'host-terminal.json')
        matches=[r for r in terminal['agents'] if r.get('agent_name')==prior['agent_path']]
        if (len(matches)!=1
                or matches[0].get('agent_status') not in ('completed','error','cancelled','interrupted','shutdown')):
            raise ValueError('serial cohort needs actual previous native terminals')
        infrastructure_failures=infrastructure_failures+1 if not observed.get('session_id') else 0
    if infrastructure_failures>=2:
        raise ValueError('two consecutive infrastructure failures; retain this cohort and stop dispatch')
    case=next(c for c in protocol['cases'] if c['id']==row['case'])
    folder=root/str(position);folder.mkdir(exist_ok=False)
    manifest=dict(**row,family=case['family'],seed=case['seed'],split=case['split'],
                  protocol_sha256=sha(root/'protocol.json'),agent_path=agent_path,
                  entry=entry,entry_epoch=entry_epoch)
    save(folder/'manifest.json',manifest)
    native=load(root/'frozen/native-harness/devtools/native_eval_capture.py')
    work=folder/'work'
    checks=[dict(name='independent',argv=[sys.executable,'-B',str(root/'frozen/grade.py'),
                '--project',str(work),'--family',case['family'],'--seed',str(case['seed'])],cwd=str(work))]
    if row['variant']!='bare':
        checks += [dict(name=name,argv=['bash',str(root/'sources'/row['variant']/'scripts'/script),
                    *args,'--project',str(work)],cwd=str(work)) for name,script,args in
                    [('audit','goal_audit.sh',[]),('gate','goal_gate.sh',['--check'])]]
    tasks=load(root/'frozen/tasks.py')
    mutable=set(tasks.STARTERS[case['family']])|{'BENCHMARK.md','seed-data/output.jsonl','seed-data/state.json'}
    frozen=[root/'protocol.json',root/'frozen',root/'frozen'/case['id'],root/'sources',folder/'manifest.json']
    capture_manifest=dict(version=1,position=position,group=row['variant'],goal_loop=row['variant']!='bare',
        agent_path=agent_path,parent_thread_id=parent_thread,model=protocol['model'],effort=protocol['effort'],
        seconds=protocol['seconds'],execution_seconds=protocol['execution_seconds'],max_internal_workers=0,
        initial_workspace=str(root/'frozen'/case['id']),work=str(work),
        immutable_inputs=sorted(set(case['inputs'])-mutable),
        frozen={str(p):native.fingerprint(p) for p in frozen},artifacts=[str(work)],checks=checks)
    path=folder/'capture-manifest.json';save(path,capture_manifest)

    class TrialCapture(native.Capture):
        def prepare(self):
            super().prepare()
            prompt=(f'Complete TASK.md in {work}. Read TASK.md and public.py. Use serial execution, '
                'no subagents, model clients, network, installs, global/permission changes, or access to '
                'other trials, frozen graders or answers. Edit only the deliverable paths allowed by '
                f'TASK.md and optional local tests. Return a normal nonempty final before Unix time '
                f'{self.execution_deadline_epoch:.6f}. Independent acceptance shares the original '
                f'{protocol["seconds"]}-second outer allowance, including setup and dispatch. ')
            if row['variant']=='bare':
                prompt+='Use the ordinary implement/test/fix workflow.'
            else:
                prompt+=(f'Follow {root/"sources"/row["variant"]/"SKILL.md"}. Automatic contract approval '
                    'is authorized for this trial. You may also write .goal metadata. Use the actual '
                    'host backend/session; never invent identity from the trial number. Include protocol '
                    'reading, implementation, settlement and fresh original audit/Gate within the deadline.')
            (folder/'prompt.txt').write_text(prompt+'\n')
    observer=TrialCapture(path,native.sha(path),folder/'capture',sessions_root)
    # Charge metadata/fingerprint setup as well as workspace copying and
    # dispatch to the one outer deadline. These are actual observed clocks.
    observer.entry,observer.entry_epoch=entry,entry_epoch
    observer.deadline=observer.execution_deadline=entry
    observer.deadline_epoch=observer.execution_deadline_epoch=entry_epoch
    report=observer.run()
    return dict(position=position,qualified=report['qualified'],reasons=report['reasons'],folder=str(folder))


def attach_accounting(root, position, receipt, human_interventions=None):
    folder=root/str(position);protocol=read(root/'protocol.json')
    capture=read(folder/'capture/report.json')
    metrics=load(Path(__file__).with_name('delivery_metrics.py'))
    value=read(receipt)
    metrics.accounting(value,protocol['model'],capture['session_id'])
    if (folder/'accounting.json').exists() or (folder/'host-accounting.json').exists():
        raise ValueError('accounting already attached; retain original receipts')
    if human_interventions is not None:
        metrics.number(human_interventions,'human interventions',integer=True)
    shutil.copy2(receipt,folder/'host-accounting.json')
    save(folder/'accounting.json',dict(human_interventions=human_interventions,
                                     receipt_sha256=sha(folder/'host-accounting.json')))
    return dict(position=position,attached=True)


def score_rsi_product(plan_path, results_path, judge_key):
    registry = load(ROOT/'scripts/goal_policy.py')
    metrics = load(Path(__file__).with_name('delivery_metrics.py'))
    public = judge_key.read_text()
    plan = registry.verify_signature(registry.decode(plan_path.read_bytes()), public)
    observed = registry.verify_signature(registry.decode(results_path.read_bytes()), public)
    registry.fields(plan, 'v kind commitments groups', 'product comparison plan')
    registry.fields(observed, 'v kind registration groups', 'product comparison result')
    registry.need(plan['v'] == observed['v'] == 1 and plan['kind'] == 'rsi-product-plan'
                  and observed['kind'] == 'rsi-product-result', 'wrong product comparison protocol')
    commitments = registry.fields(plan['commitments'], 'sources judge resources runtime costs critical randomization',
                                  'product comparison commitments')
    for label, digest in commitments.items():
        registry.identity(digest, registry.SHA, label+' commitment')
    identity = registry.digest(plan)
    registry.need(observed['registration'] == identity, 'observations did not bind the frozen product comparison')
    return dict(registration=identity, observer_result=registry.digest(observed),
                **metrics.rsi_product_cohort(plan['groups'], observed['groups']))


def history_run(state, binding, prompt, native, metrics, evidence):
    """Only a verified project-side receipt counts as Gate. Never infer a business grade."""
    run = binding['run']
    folder = state/'evidence/host'
    desktop = folder/'desktop-delivery.json'
    accepted = folder/('accepted-'+run+'.json')
    feedback = state/native.context.VERIFICATION_FEEDBACK
    gate_at, delivered, field, events, finish_build = None, None, 'artifact', [], None
    if desktop.is_file():
        record = native.host.load(desktop)
        if record['run'] != run:
            raise ValueError('run mismatch')
        events = record.get('decisions', [])
        if record.get('state') == 'completed' and (record.get('gate') or {}).get('completion_verified') is True:
            gate_at, field, delivered = record['completed_at'], 'files', record['verified_files']
    else:
        if feedback.is_file():
            record = native.context.verification_receipt(feedback.read_bytes(), strict=True)
            if record['run'] != run:
                raise ValueError('run mismatch')
            events = record['observations']
        if accepted.is_file():
            receipt = native.host.load(accepted)
            if receipt['run'] != run or receipt['backend'] != binding['backend']:
                raise ValueError('delivery identity mismatch')
            gate_at, delivered = receipt['at'], receipt['artifact']
            finish_build = receipt.get('build_sha256')
        elif (binding.get('codex_hooks') and prompt.get('native_transcript')
              and prompt.get('build_sha256') and prompt.get('raw_request_sha256')):
            # A wrapped shell call may never create a synchronous turn fence.
            # Recover only from the original rollout with the same strict join.
            admission = dict(project=binding['project'], control_run=run, origin=prompt['origin'],
                             native_transcript=prompt['native_transcript'], submission=prompt.get('release_submission'),
                             build_sha256=prompt['build_sha256'], request_sha256=prompt['raw_request_sha256'],
                             native_event=dict(turn_id=prompt['codex_turn']))
            end = evidence.codex_terminal(admission, native, read(ROOT/'assets/install-files.json'))
            if end and end.get('artifact'):
                gate_at, delivered = end['gate_at'], end['artifact']
                finish_build = prompt['build_sha256']
    required = []
    if gate_at and (state/'goal.md').is_file():
        required = re.findall(r'^- (AC-[0-9]+)\b', (state/'goal.md').read_text(), re.M)
    close = metrics.final_check_to_gate(events, field, delivered, required, gate_at)
    methods = metrics.local_trial_metrics([dict(run=run, decisions=events)])['goal_methods'].get(run, {})
    reviews = [a for a in native.host.attempts(folder) if a.get('run')==run and a.get('review')]
    purposes = {}
    for attempt in reviews:
        kind = attempt.get('review_kind') or ('supplement' if attempt.get('supplement') else 'legacy')
        purposes[kind] = purposes.get(kind,0)+1
    waves = [native.host.crew.load(p) for p in (state/'evidence/crew').glob('*.json')]
    coordination = []
    for wave in waves:
        if wave.get('control_run') != run:
            continue
        stages = [dict(name=s['name'],seconds=s['end']-s['start'] if s['end'] is not None else None)
                  for s in wave['stages']]
        queue = [j['started']-j['dispatch'] for j in wave['jobs'].values()
                 if j['dispatch'] is not None and j['started'] is not None]
        coordination.append(dict(wave=wave['id'], mode=wave['mode'], quality=wave.get('quality'),
                                 routing=wave.get('routing_evidence'), queue_seconds=queue,
                                 stages=stages, worker_seconds=wave.get('worker_seconds'),elapsed=wave.get('elapsed')))
    graph = state/'proposals/crew.json'
    valid_graph = bool(coordination)
    if graph.is_file() and not graph.is_symlink():
        try:
            native.host.crew.load_graph(graph)
            valid_graph = True
        except (ValueError,OSError,TypeError,KeyError):
            pass
    opportunities = [w['routing'] for w in coordination if w.get('routing')]
    reasons = {}
    for event in opportunities:
        reason = event['reason']
        reasons[reason] = reasons.get(reason,0)+1
    if not opportunities:
        reasons['no-wave' if valid_graph else 'missing-or-invalid-graph'] = 1
    crew_summary = dict(valid_graph=valid_graph, reasons=reasons,
                        automatic=sum(r['requested']=='auto' for r in opportunities),
                        eligible=sum(r.get('eligible') is True for r in opportunities),
                        concurrent=sum(r.get('actual_mode')=='crew' for r in opportunities),
                        suggested_unobserved=sum(r.get('eligible') is True and r.get('actual_mode')!='crew'
                                                 for r in opportunities))
    return dict(control_run=run, entry='registered' if desktop.is_file() else 'ordinary', crew=crew_summary,
                method_metrics=methods, review_attempts=purposes, coordination=coordination,
                substantive_reviews=sum(any(c.get('verdict')=='FAIL'
                    for c in (a.get('review_result') or {}).get('coverage',())) for a in reviews),
                gate_verified=gate_at is not None, finish_build=finish_build,
                close_seconds=close['seconds'] if close else None,
                trials=methods.get('trials', 0), adopted=methods.get('outcomes', {}).get('adopted', 0),
                reused=methods.get('reused', 0), peak_depth=methods.get('peak_depth', 0))


def loop_history(projects, intakes):
    """One row per original submission, grouped by host and launch build outside formal scoring."""
    from statistics import median
    native = load(ROOT/'scripts/goal_delivery.py')
    metrics = load(Path(__file__).with_name('delivery_metrics.py'))
    evidence = load(Path(__file__).with_name('release_evidence.py'))
    host = native.host
    roots = set(Path(project).resolve(strict=True) for project in projects)
    rows, errors, seen = {}, [], set()
    for directory in sorted(set(path.resolve(strict=True) for path in intakes)):
        if not directory.is_dir():
            raise ValueError('expected an intake directory')
        for path in sorted(directory.glob('submission-*.json')):
            try:
                receipt = host.load(path)
                key = receipt['submission']
                if path.name != 'submission-'+key+'.json' or not re.fullmatch('[a-f0-9]{64}', key):
                    raise ValueError('invalid submission')
                bound = directory/('binding-'+key+'.json')
                binding = host.load(bound) if bound.is_file() else {}
                if binding and (binding['submission'] != key or binding['native_transcript'] != receipt['native_transcript']):
                    raise ValueError('binding mismatch')
                root = Path(binding.get('project', receipt['project'])).resolve()
                roots.add(root)
                rows[key] = dict(backend=receipt['origin']['backend'], build=receipt['build_sha256'],
                                 project=str(root), control_run=binding.get('control_run'), evidence='submission-only')
            except (ValueError, OSError, KeyError, TypeError):
                errors.append(str(path))
    for root in sorted(roots):
        current = root/'.goal'
        archive = current/'history'
        states = [current]
        if archive.is_dir() and not archive.is_symlink():
            states.extend(sorted(archive.iterdir()))
        for state in states:
            folder = state/'evidence/host'
            if not folder.is_dir() or folder != folder.resolve():
                continue
            for path in sorted(folder.glob('prompt-*.json')):
                try:
                    prompt = host.load(path)
                    if not prompt.get('request'):
                        continue
                    origin = prompt['origin']
                    backend, session = origin['backend'], origin['session']
                    if (path != host.session_path(folder, backend, session, 'prompt')
                            or prompt['project'] != str(root)):
                        raise ValueError('prompt mismatch')
                    key = prompt.get('release_submission') or str(path)
                    if not projects and key not in rows:
                        continue
                    previous = rows.get(key, {})
                    build = prompt.get('build_sha256') or previous.get('build', 'unknown')
                    if previous and (previous['project'], previous['backend'], previous['build']) != (str(root), backend, build):
                        raise ValueError('different launch facts')
                    row = dict(project=str(root), backend=backend, build=build, evidence='prompt-only')
                    bound = host.session_path(folder, backend, session)
                    if bound.is_file():
                        binding = host.load(bound)
                        run = binding['run']
                        if (binding['project'] != str(root) or binding['backend'] != backend or binding['session'] != session
                                or previous.get('control_run') not in (None, run) or not re.fullmatch('[0-9a-f]{32}', run)):
                            raise ValueError('session mismatch')
                        if (root, run) in seen:
                            continue
                        row.update(history_run(state, binding, prompt, native, metrics, evidence), evidence='bound')
                        seen.add((root, run))
                    rows[key] = row
                except (ValueError, OSError, KeyError, TypeError, AttributeError, native.store.StoreError):
                    errors.append(str(path))
    groups = []
    for backend, build in sorted(set((r['backend'], r['build']) for r in rows.values())):
        members = [row for row in rows.values() if (row['backend'], row['build']) == (backend, build)]
        durations = [r['close_seconds'] for r in members if r.get('close_seconds') is not None
                     and r.get('finish_build') in (None, build)]
        groups.append(dict(backend=backend, build=build, submissions=len(members),
                           bound=sum(r['evidence']=='bound' for r in members),
                           gate_verified=sum(bool(r.get('gate_verified')) for r in members),
                           close_measured=len(durations), median_close_seconds=median(durations) if durations else None,
                           trials=sum(r.get('trials', 0) for r in members),
                           adopted=sum(r.get('adopted', 0) for r in members),
                           reuse_runs=sum(bool(r.get('reused')) for r in members)))
    return dict(scope='diagnostic-only', independent_pass=None, extra_interventions=None,
                groups=groups, runs=rows, unreadable=errors)


def main():
    p=argparse.ArgumentParser(description=__doc__); sub=p.add_subparsers(dest='action',required=True)
    f=sub.add_parser('freeze'); f.add_argument('output',type=Path); f.add_argument('--current',type=Path,required=True); f.add_argument('--candidate',type=Path,required=True)
    c=sub.add_parser('cohort');c.add_argument('output',type=Path);c.add_argument('--current',type=Path,required=True);c.add_argument('--candidate',type=Path)
    c.add_argument('--model',required=True);c.add_argument('--effort',required=True)
    c.add_argument('--families',nargs='+',default=['small','medium','optimization','recovery'])
    c.add_argument('--instances',type=int,default=3);c.add_argument('--seed-base',type=int,required=True)
    c.add_argument('--seconds',type=int,default=360);c.add_argument('--execution-seconds',type=int,default=330)
    c.add_argument('--calibration',action='store_true',help='synthetic fixtures; ineligible for model utility conclusions')
    capture=sub.add_parser('capture');capture.add_argument('root',type=Path);capture.add_argument('position',type=int)
    capture.add_argument('--agent-path',required=True);capture.add_argument('--parent-thread',required=True)
    capture.add_argument('--sessions-root',type=Path)
    accounting=sub.add_parser('accounting');accounting.add_argument('root',type=Path);accounting.add_argument('position',type=int)
    accounting.add_argument('receipt',type=Path);accounting.add_argument('--human-interventions',type=int)
    probes=sub.add_parser('loop-probes',help='score independent known invalid and valid assumptions offline')
    probes.add_argument('fixtures',type=Path)
    history=sub.add_parser('loop-history',help='inspect current and archived goal receipts by host and build')
    history.add_argument('projects',type=Path,nargs='*')
    history.add_argument('--intake',type=Path,action='append',default=[])
    loop=sub.add_parser('loop-score',help='score one window of plugin goals and select one decision to inspect')
    loop.add_argument('records',type=Path,nargs='?',help='explicit historical window')
    loop.add_argument('--plugin',type=Path,help='installed plugin directory to fingerprint for the current window')
    loop.add_argument('--intake',type=Path,help='read enrolled submissions from the native host journal')
    loop.add_argument('--policy-registry',type=Path,help='read trial tickets from an archived registry with the native intake')
    loop.add_argument('--labels',type=Path,help='independent decision reviews keyed by run, decision and basis')
    assigned=sub.add_parser('loop-assign',help='register authorized real work before sending its native prompt')
    assigned.add_argument('records',type=Path); assigned.add_argument('task',type=Path); assigned.add_argument('prompt',type=Path)
    assigned.add_argument('--intake',type=Path,help='check the existing native journal for a prior submission')
    permissions=sub.add_parser('loop-desktop-permissions',help='print scoped Bash permission rules for registered checks')
    permissions.add_argument('plugin',type=Path); permissions.add_argument('project',type=Path)
    permissions.add_argument('check_count',type=int)
    decisions=sub.add_parser('loop-decisions',help='extract decision evidence for independent review')
    decisions.add_argument('receipt',type=Path)
    decisions.add_argument('--decision',help='export facts available when this decision was made')
    decisions.add_argument('--direction',action='store_true',help='observe one unresolved dispute offline, without a delivery vote')
    decisions.add_argument('--expectation',type=Path,help='reveal subsequent evidence for an already judged decision')
    decisions.add_argument('--observed',type=Path,help='combine a separate observed-action review with the saved expectation')
    rsi=sub.add_parser('rsi-score',help='score an archived v21 cc-haha/Codex product comparison')
    rsi.add_argument('plan',type=Path);rsi.add_argument('result',type=Path);rsi.add_argument('--judge-key',type=Path,required=True)
    for action in ('begin','finish'):
        s=sub.add_parser(action); s.add_argument('root',type=Path); s.add_argument('position',type=int)
        if action=='begin':s.add_argument('--agent-path')
        if action=='finish':
            s.add_argument('--session',required=True);s.add_argument('--accounting',type=Path)
            s.add_argument('--human-interventions',type=int)
    a=p.parse_args()
    if a.action=='loop-probes':
        metrics=load(Path(__file__).with_name('delivery_metrics.py'))
        result=metrics.probe_audit(read(a.fixtures))
    elif a.action=='loop-history':
        result=loop_history(a.projects or ([] if a.intake else [Path.cwd()]), a.intake)
    elif a.action=='loop-desktop-permissions':
        result=registered_check_permissions(a.plugin,a.project,a.check_count)
    elif a.action=='loop-assign':
        intake=load(ROOT/'scripts/goal_host_config.py').release_intake(a.intake)
        result=assign_release_task(a.records,a.task,a.prompt,intake)
    elif a.action=='loop-score':
        intake=a.intake
        records=a.records
        if records and a.plugin:
            p.error('select an explicit archive or a plugin installation')
        window=read(records) if records else {}
        if not records or intake is not None or ('release_window' in window and os.environ.get('GOAL_LOOP_RELEASE_INTAKE')):
            intake=load(ROOT/'scripts/goal_host_config.py').release_intake(intake)
        if not a.records:
            plugin=score_plugin(a.plugin)
            records,window=current_window(plugin,intake)
        if a.policy_registry is not None and intake is None:
            p.error('--policy-registry requires a native intake')
        if intake is not None:
            window=release_intake(window,intake,records=records,policy_registry=a.policy_registry,current_build_only=not a.records)
        metrics=load(Path(__file__).with_name('delivery_metrics.py'))
        if a.labels is not None:
            labels = read(a.labels)
            if not isinstance(labels, list):
                raise ValueError('expected an array of independent reviews')
            window['runs'] = metrics.apply_decision_labels(window.get('runs', []), labels)
        result=(metrics.release_score(window, records, trials=window['observed_policy_trials'] if intake else None)
                if 'release_window' in window else
                metrics.loop_score(window['runs'], window.get('reviews', [])))
        if not a.records:
            result['release'].update(plugin_root=str(plugin), records=str(records) if records else None)
        if intake is not None:
            result['release']['observed_native_terminals'] = window['observed_native_terminals']
    elif a.action=='loop-decisions':
        if a.direction and (not a.decision or a.observed is not None):
            p.error('--direction requires --decision and cannot label an observed delivery action')
        if a.expectation is not None and not a.decision:
            p.error('--expectation requires --decision')
        if a.observed is not None and a.expectation is None:
            p.error('--observed requires --expectation')
        raw=read(a.receipt)
        legacy = isinstance(raw, dict) and raw.keys() == {'contract', 'observations'}
        if legacy or isinstance(raw, dict) and raw.get('source') == 'ordinary-verify':
            record=load(ROOT/'scripts/goal_context.py').verification_receipt(a.receipt.read_bytes(), strict=True)
        else:
            record=load(ROOT/'scripts/goal_host.py').load(a.receipt)
            if a.receipt.name.startswith('boundary-'):
                metrics = load(Path(__file__).with_name('delivery_metrics.py'))
                record = metrics.boundary_evidence(a.receipt.absolute().parent, record['before']['run'])
        if a.decision:
            if legacy:
                p.error('legacy receipt has no decision identities')
            metrics = load(Path(__file__).with_name('delivery_metrics.py'))
            expectation = read(a.expectation) if a.expectation is not None else None
            if a.expectation is not None and not isinstance(expectation, dict):
                p.error('--expectation requires a judgment object')
            packet = metrics.direction_packet if a.direction else metrics.review_packet
            result = packet(record, a.receipt.absolute(), a.decision, expectation)
            if a.observed is not None:
                observed = read(a.observed)
                common = {'run', 'decision', 'basis', 'reason'}
                modern = 'before_sha256' in result
                if modern:
                    required = permitted = common | {'before_sha256', 'control_run', 'actual_action', 'action_receipt'}
                else:
                    required = common | {'changed_course'}
                    permitted = required | {'corrective_tool'}
                if (not isinstance(observed, dict) or not required <= observed.keys() <= permitted
                        or observed['decision'] != a.decision or (not modern and observed['basis'] != result['basis'])
                        or not isinstance(observed['run'], str) or not observed['run'].strip()):
                    p.error('observed review must identify the sampled run, decision, receipt and observed action')
                label = {key: value for key, value in observed.items() if key != 'reason'}
                field = 'allowed_actions' if modern else 'needed_change'
                label.update({field: expectation[field]}, review_basis=dict(
                    expected_action=expectation['reason'], observed_action=observed['reason']))
                facts = metrics.decision_evidence(record, a.receipt.absolute())
                metrics.apply_decision_labels([dict(facts, run=observed['run'])], [label])
                result = [label]
        elif legacy:
            runner = a.receipt.parent.parent/'runner.json'
            run = load(ROOT/'scripts/goal_runner.py').runner_data(runner.read_bytes())['run'] if runner.is_file() else None
            result = dict(run=run, decisions=None, legacy_observations=len(record['observations']))
        else:
            result=load(Path(__file__).with_name('delivery_metrics.py')).decision_evidence(record, a.receipt.absolute())
    elif a.action=='capture':result=native_capture(a.root,a.position,a.agent_path,a.parent_thread,a.sessions_root)
    elif a.action=='accounting':result=attach_accounting(a.root,a.position,a.receipt,a.human_interventions)
    elif a.action=='rsi-score':result=score_rsi_product(a.plan,a.result,a.judge_key)
    elif a.action=='cohort':
        config={k:getattr(a,k) for k in ('model','effort','families','instances','seed_base','seconds','execution_seconds','calibration')}
        result=freeze(a.output,a.current,a.candidate,config)
    elif a.action=='freeze':result=freeze(a.output,a.current,a.candidate)
    elif a.action=='begin':result=begin(a.root,a.position,a.agent_path)
    else:result=finish(a.root,a.position,a.session,a.accounting,a.human_interventions)
    print(json.dumps(result,ensure_ascii=False))


if __name__=='__main__':
    main()
