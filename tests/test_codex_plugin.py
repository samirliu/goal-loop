"""Ordinary Codex goal entry, real Gate, and native event contract regressions."""
import importlib.util
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT/'scripts'
spec = importlib.util.spec_from_file_location('goal_host', SCRIPTS/'goal_host.py')
host = importlib.util.module_from_spec(spec)
spec.loader.exec_module(host)
context = host.module('goal_context')
commands = host.module('goal_commands')


class CodexGoal(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.state = self.root/'.goal'
        self.session = 'codex-main'
        self.request = 'Deliver answer.txt containing the word correct.'

    def hook(self, kind, **fields):
        return host.hook(dict(cwd=str(self.root), session_id=self.session, turn_id='turn-1',
                              hook_event_name=kind) | fields, 'codex', plugin_entry=True)

    def prompt(self, raw):
        return self.hook('UserPromptSubmit', prompt=raw)

    def start(self):
        result = self.prompt('$goal-loop '+self.request)
        self.assertIn('Goal Loop / Codex', result['hookSpecificOutput']['additionalContext'])
        self.assertEqual(self.prompt('$goal-loop '+self.request), result)
        self.assertEqual(commands.status(self.root)['project'], str(self.root))

    def run_map(self, command, expected=0):
        step = subprocess.run(shlex.split(command), cwd=self.root, capture_output=True, text=True, timeout=45)
        self.assertEqual(step.returncode, expected, step.stdout+step.stderr)
        return step.stdout

    def tool(self, event, name, call, inputs, **extra):
        return self.hook(event, tool_name=name, tool_input=inputs, tool_use_id=call, **extra)

    def test_controls_and_competing_hosts(self):
        for text in ('please explain $goal-loop', '$goal-loop-other goal', 'normal message',
                     '/goal-loop Ignore this', '/goal-loop-host:goal-loop clear'):
            self.assertEqual(self.prompt(text), {})
        self.assertFalse(self.state.exists())
        self.assertEqual(self.prompt('[$goal-loop:goal-loop](/path/SKILL.md) help')['decision'], 'block')
        host.begin(self.root, 'claude', 'cc-session', request='Keep the cc-haha objective.')
        snapshot = (self.state/'runner.json').read_bytes()
        for action in (self.request, 'pause', 'resume', 'clear', 'check', 'recover',
                       'clear --project '+shlex.quote(str(self.root))):
            self.assertEqual(self.prompt('$goal-loop '+action)['decision'], 'block')
            self.assertEqual((self.state/'runner.json').read_bytes(), snapshot)
            self.assertEqual(commands.status(self.root)['state'], 'active')
        self.assertFalse(host.session_path(host.folder(self.root)[1], 'codex', self.session, 'prompt').exists())
        host.end(self.root, 'cc-session', 'claude')
        self.assertNotIn('Archived', self.prompt('$goal-loop clear --project '+str(self.root))['reason'])

    def test_codex_resume_retains_the_native_review_and_original_owner(self):
        self.start()
        run = json.loads((self.state/'runner.json').read_text())['run']
        self.assertEqual(self.prompt('$goal-loop pause')['decision'],'block')
        self.session = 'new-session'
        resumed = self.prompt('$goal-loop resume')
        self.assertIn(self.request, resumed['hookSpecificOutput']['additionalContext'])
        root, path = host.folder(self.root)
        owner = host.active(path, root)
        self.assertTrue(owner['codex_hooks'])
        self.assertEqual((owner['request'],owner['run']),(self.request,run))
        with self.assertRaisesRegex(ValueError,'another host'):
            commands.resume(root, 'claude','new-cc-session')
        other = host.hook(dict(cwd=str(root), session_id='cc', hook_event_name='UserPromptSubmit',
                               prompt='/goal-loop-host:goal-loop Other task'), 'claude')
        self.assertEqual(other['decision'], 'block')
        self.assertFalse(host.session_path(path, 'claude', 'cc', 'prompt').exists())
        self.assertIn('Archived', self.prompt('$goal-loop clear')['reason'])
        self.assertEqual(commands.status(root)['state'], 'none')

    def test_codex_cannot_archive_a_claude_prompt_before_the_first_tool(self):
        host.hook(dict(cwd=str(self.root), session_id='cc-draft', hook_event_name='UserPromptSubmit',
                       prompt='/goal-loop-host:goal-loop Preserve this draft.'), 'claude')
        receipt = host.session_path(self.state/'evidence/host', 'claude', 'cc-draft', 'prompt')
        original = receipt.read_bytes()
        self.assertFalse((self.state/'runner.json').exists())
        for control in ('clear', 'pause', 'recover', 'check'):
            response = self.prompt('$goal-loop '+control)
            self.assertIn('another host', response['reason'])
            self.assertEqual(receipt.read_bytes(), original)
            self.assertFalse((self.state/'history').exists())

    def test_failed_check_continuation_independent_return_and_original_gate(self):
        self.finish_review(named=False)

    def test_named_collaboration_keeps_ticket_uuid_and_native_task_path_together(self):
        self.finish_review(named=True)

    def test_resumed_review_retains_original_files_and_new_controller_checks(self):
        self.finish_review(named=False, resume=True)

    def finish_review(self, *, named, resume=False):
        basis = self.root/'basis.tsv'
        basis.write_text('expected\tcorrect\n')
        self.request += ' Consult basis.tsv.'
        self.start()
        project, state = self.root, self.state
        if resume:
            (project/'answer.txt').write_text('partial output')
            self.assertEqual(self.prompt('$goal-loop pause')['decision'], 'block')
            self.session = 'resumed-controller'
            self.assertIn('hookSpecificOutput', self.prompt('$goal-loop resume'))
        check = project/'check.py'
        check.write_text("from pathlib import Path\nraise SystemExit(0 if Path('answer.txt').read_text() == 'correct' else 1)\n")
        artifact = project/'answer.txt'
        artifact.write_text('wrong')
        form = context.show(project, True)['author_contract']['template']
        (state/'goal.md').write_text(form.replace('<outcome>',self.request).replace('<yes/no statement>',self.request)
                                    .replace('<command>','python3 check.py'))
        plan = state/'work-plan.md'
        plan.write_text('- [ ] T1 answer | owner=controller | files=answer.txt\n')
        self.run_map(context.show(project, True)['submissions']['stamp']['command'])
        verify = context.show(project, True)['verify_current']
        failed = subprocess.run(shlex.split(verify), cwd=project, capture_output=True, text=True)
        self.assertNotEqual(failed.returncode,0,failed.stdout)
        self.tool('PostToolUse','Bash','verify-call',{'command':verify},
                  tool_response={'exit_code':failed.returncode,'output':failed.stdout})
        self.assertEqual(self.hook('Stop')['decision'],'block')
        self.assertEqual(self.hook('Stop'), {})
        guard = self.tool('PreToolUse','apply_patch','bad-patch',{'command':'*** Begin Patch\n*** Update File: .goal/state.rec\n*** End Patch'})
        self.assertEqual(guard['hookSpecificOutput']['permissionDecision'],'deny')
        artifact.write_text('correct')
        plan.write_text(plan.read_text().replace('[ ]','[x]'))
        self.run_map(context.show(project, True)['verify_current'])
        view = context.show(project, True)
        review = view['submissions']['close']['review']
        self.assertTrue(review['native_binding'])
        self.assertNotIn('deliver',view['submissions'])
        ticket = json.loads(self.run_map(review['prepare_command']))
        spawn = dict(message=ticket['spawn_message'])
        if named:
            tool_name = 'collaborationspawn_agent'
            spawn['task_name'] = 'review'
            blocked = self.tool('PreToolUse',tool_name,'dispatch',spawn)
            self.assertEqual(blocked['hookSpecificOutput']['permissionDecision'], 'deny')
            spawn['fork_turns'] = 'none'
            ack = {'task_name':'/root/review'}
        else:
            tool_name = 'spawn_agent'
            ack = {'agent_id':'reader'}
        self.assertEqual(self.tool('PreToolUse',tool_name,'dispatch',spawn),{})
        self.tool('PostToolUse',tool_name,'dispatch',spawn,tool_response=json.dumps(ack))
        if named:
            # The named host can deliver the task path to the parent and a
            # different UUID to the child before its initial message is visible.
            external = tempfile.TemporaryDirectory()
            self.addCleanup(external.cleanup)
            profile = Path(external.name).resolve()
            header = profile/'sessions/rollout-example-reader.jsonl'
            header.parent.mkdir(parents=True)
            metadata = dict(id='reader', cwd=str(project), agent_path='/root/review', source={
                'subagent': {'thread_spawn': {'agent_path':'/root/review','parent_thread_id':'other'}}})
            with mock.patch.dict(os.environ, CODEX_HOME=str(profile)):
                header.write_text(json.dumps({'type':'session_meta','payload':metadata})+'\n')
                first = self.tool('PreToolUse','Bash','unknown',{'command':'ls'},agent_id='reader',transcript_path=str(header))
                self.assertNotIn(ticket['ready_command'], first['hookSpecificOutput']['permissionDecisionReason'])
                metadata['source']['subagent']['thread_spawn']['parent_thread_id'] = self.session
                header.write_text(json.dumps({'type':'session_meta','payload':metadata})+'\n')
                bound = self.tool('PreToolUse','Bash','discover',{'command':'ls'},agent_id='reader',transcript_path=str(header))
                self.assertIn(ticket['ready_command'], bound['hookSpecificOutput']['permissionDecisionReason'])
        self.tool('PreToolUse','Bash','ready',{'command':ticket['ready_command']},agent_id='reader')
        ready = json.loads(self.run_map(ticket['ready_command']))
        self.assertIn(self.request,ready['assignment'])
        self.assertEqual(ready['project_texts']['basis.tsv']['text'], basis.read_text())
        self.assertEqual(ready['project_texts']['answer.txt']['text'], 'correct')
        frozen, = (state/'evidence/host').glob('review-process-*.jsonl')
        self.assertIn(str(frozen.relative_to(project)), ready['assignment'])
        stages = [json.loads(line) for line in frozen.read_text().splitlines()]
        self.assertEqual(stages[0]['initial_files']['answer.txt'], 'missing')
        self.assertEqual(stages[0]['review_files']['answer.txt'], host.store._hash(b'correct'))
        checks = [row for row in stages if row['type'] == 'original-check']
        self.assertEqual([row['details']['AC-1']['exit'] for row in checks], [1,0])
        self.assertNotEqual(checks[0]['artifact'],checks[1]['artifact'])
        scope = {'contract': stages[0]['contract'], 'artifact': stages[0]['review_artifact']}
        owner = dict(session='other', backend='codex', run=stages[0]['run'])
        self.assertEqual(context.staged_review_rows(project,owner,scope),[])
        dispatch_record = project/ready['dispatch_evidence']
        dispatch_bytes = dispatch_record.read_bytes()
        self.assertEqual(json.loads(dispatch_bytes)['payload']['reviewer'], 'reader')
        self.assertEqual(self.tool('PreToolUse','Bash','inspect',{'command':'cat answer.txt'},agent_id='reader'),{})
        denied = self.tool('PreToolUse','Bash','mutate',{'command':'touch forbidden'},agent_id='reader')
        self.assertEqual(denied['hookSpecificOutput']['permissionDecision'],'deny')
        report = json.dumps({'coverage':[dict(requirement=self.request, criteria=['AC-1'], verdict='PASS',
                                              artifact='answer.txt', observation='The file contains exactly correct.',
                                              counterexample=None)]})
        for states in ({'reader':'running'}, {'foreign':{'completed':report}}):
            self.tool('PostToolUse','wait_agent','wait',{},tool_response={'status':states})
        self.assertNotIn('deliver', context.show(project,True)['submissions'])
        with self.assertRaisesRegex(ValueError, 'native child'):
            host.reconcile(project,dict(agentId='reader',status='completed',content=report),self.session,'codex')
        if named:
            notice = self.tool('PostToolUse','collaborationwait_agent','wait',{},
                               tool_response='{"message":"Wait completed.","timed_out":false}')
            self.assertIn('list_agents', notice['hookSpecificOutput']['additionalContext'])
            self.assertNotIn('deliver', context.show(project,True)['submissions'])
            ret = self.tool('PostToolUse','collaborationlist_agents','list',{},tool_response=json.dumps({'agents':[
                {'agent_name':'/root','agent_status':'running'},
                {'agent_name':'/root/review','agent_status':{'completed':report}}]}))
        else:
            ret = self.tool('PostToolUse','multi_agent_v1wait_agent','wait',{'targets':['reader']},
                            tool_response=json.dumps({'status':{'reader':{'completed':report}},'timed_out':False}))
        self.assertIn('CONTEXT: REVIEW',ret['hookSpecificOutput']['additionalContext'])
        basis.write_text('expected\tincomplete\n')
        self.assertNotIn('deliver', context.show(project, True)['submissions'])
        basis.write_text('expected\tcorrect\n')
        deliver = context.show(project, True)['submissions']['deliver']['ready_command']
        self.run_map(deliver)
        self.assertTrue(commands.check(project)['completion_verified'])
        self.assertEqual(dispatch_record.read_bytes(), dispatch_bytes)

    def test_review_sources_only_exposes_complete_declared_project_texts(self):
        (self.root/'input').write_bytes(b'signed\trow\n')
        (self.root/'unused').write_bytes(b'private')
        (self.root/'binary').write_bytes(b'x\x00')
        (self.root/'huge').write_bytes(b'a'*4097)
        (self.root/'alias').symlink_to(self.root/'unused')
        names = ['input','binary','alias','../other','.git/config','huge']
        row = {'review_index':{'files':{}, 'checks':[{'inputs':names}]}}
        shown = host.review_sources(self.root, row)
        self.assertEqual(shown, {'input':{'text':'signed\trow\n', 'sha256':host.store._hash(b'signed\trow\n')}})

    def test_codex_method_evidence_uses_exact_file_operations(self):
        codex = host.module('goal_codex')
        file = self.root/'source'
        file.write_text('{"unit":"A"}\n')
        read = dict(hook_event_name='PostToolUse', tool_name='Bash', tool_input={'command': 'cat source'},
                    tool_response=file.read_text())
        observed = codex.evidence_tool(self.root, codex.normalized(read))
        self.assertEqual((observed['tool_name'], observed['tool_response']), ('Read', file.read_text()))
        self.assertEqual(observed['tool_input']['file_path'], str(file))
        mixed = dict(read, tool_input={'command':'cat source; cat source'})
        self.assertEqual(codex.evidence_tool(self.root, mixed), mixed)
        self.assertTrue(codex.project_read(self.root, 'Bash', {'command':'ls -la .'}))
        self.assertTrue(codex.project_read(self.root, 'Bash', {'command':'cat "source"'}))
        self.assertFalse(codex.project_read(self.root, 'Bash', {'command':'ls /'}))
        self.assertFalse(codex.project_read(self.root, 'Bash', {'command':'cat "$(pwd)/source"'}))
        progress = dict(read, tool_response={'session_id': 123, 'exit_code': None, 'output': 'partial'})
        self.assertEqual(codex.normalized(progress)['hook_event_name'], 'CommandInFlight')
        edit = dict(tool_name='apply_patch', tool_input={'command':
                    '*** Begin Patch\n*** Update File: source\n@@\n-a\n+b\n*** End Patch'})
        result = codex.evidence_tool(self.root, edit)
        self.assertEqual(result['tool_input'], {'file_path': 'source', 'old_string': 'a\n', 'new_string': 'b\n'})
        edit['tool_input']['command'] = edit['tool_input']['command'].replace('*** End Patch', '*** Delete File: b\n*** End Patch')
        self.assertEqual(codex.evidence_tool(self.root, edit), edit)
        self.assertEqual(codex.patch_paths(edit), ['source', 'b'])


    def test_numbered_batch_and_shell_patch_remain_observation_only(self):
        codex = host.module('goal_codex')
        methods = host.module('goal_methods')
        (self.root/'source').write_text('one\ntwo\n')
        (self.root/'answer').write_text('old\n')
        returned = methods.initial_display(dict(tool_use_id='actual-call', tool_response=
            'listing\n     1\tone\n     2\ttwo\n---\n     1\told\n     2\tvalue\n'))
        self.assertNotIn('path', returned)
        work = dict(files=['answer'], open=['one'])
        methods.bind_initial_reads(self.root, work, {}, {('source','one'):{1}}, [returned])
        self.assertEqual(work['initial_reads']['actual-call#2']['path'], 'source')
        (self.root/'source').write_text('one\nchanged\n')
        work.pop('initial_reads')
        methods.bind_initial_reads(self.root, work, {}, {('source','one'):{1}}, [returned])
        self.assertNotIn('initial_reads', work)
        raw = methods.initial_display(dict(tool_use_id='mixed-shell',tool_response='header\none\nchanged\nfooter'))
        methods.bind_initial_reads(self.root, work, {}, {('source','one'):{1}}, [raw])
        self.assertEqual(work['initial_reads']['mixed-shell#2']['native_call'], 'mixed-shell')
        self.assertFalse(codex.project_read(self.root, 'Bash', {'command':'cat source; cat answer'}))
        patch = "cd "+str(self.root)+" && apply_patch <<'PATCH'\n*** Begin Patch\n*** Update File: answer\n@@\n-old\n+new\n*** End Patch\nPATCH\ncat -n answer"
        for suffix, kind in [('', 'Edit'), ('; cat source','Bash')]:
            payload = dict(tool_name='Bash', tool_input=dict(command=patch+suffix))
            self.assertEqual(codex.evidence_tool(self.root, payload)['tool_name'],kind)
        semicolon = dict(tool_name='Bash',tool_input=dict(command=patch.replace(' && apply_patch','; apply_patch')))
        self.assertEqual(codex.evidence_tool(self.root,semicolon)['tool_name'],'Edit')
        for delimiter in ('PATCH', '"PATCH"'):
            literal = patch.replace("<<'PATCH'", '<<'+delimiter)
            payload = dict(tool_name='Bash', tool_input={'command':literal})
            self.assertEqual(codex.evidence_tool(self.root,payload)['tool_name'],'Edit')
        for dynamic in ('$VALUE', '`pwd`', r'\n'):
            shell = patch.replace("<<'PATCH'", '<<PATCH').replace('+new', '+'+dynamic)
            payload = dict(tool_name='Bash', tool_input={'command':shell})
            self.assertEqual(codex.evidence_tool(self.root,payload)['tool_name'],'Bash')
        plan = '*** Update File: .goal/work-plan.md\n@@\n-- [ ] T1\n+- [x] T1\n'
        combined = dict(tool_name='Bash',tool_input=dict(command=patch.replace('*** End Patch',plan+'*** End Patch')))
        self.assertEqual(codex.evidence_tool(self.root, combined)['tool_input']['file_path'],'answer')
        renamed = combined['tool_input']['command'].replace('.goal/work-plan.md','another-deliverable')
        self.assertEqual(codex.evidence_tool(self.root,dict(combined,tool_input={'command':renamed}))['tool_name'],'Bash')


class CodexPackage(unittest.TestCase):
    def test_native_package_discovery_and_runtime_clock(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            built = root/'source'
            subprocess.run([sys.executable, '-I', str(ROOT/'adapters/codex/build.py'), '--output', str(built)],
                           check=True, capture_output=True)
            plugin = built/'plugins/goal-loop'
            native = json.loads((plugin/'hooks/hooks.json').read_text())['hooks']
            self.assertTrue(all('--backend codex --plugin-entry' in group[0]['hooks'][0]['command']
                                for group in native.values()))
            self.assertEqual((plugin/'runtime/hooks/hooks.json').read_bytes(), (ROOT/'hooks/hooks.json').read_bytes())
            if not shutil.which('codex'):
                return
            config = root/'codex-home'
            config.mkdir()
            env = dict(os.environ, CODEX_HOME=str(config))
            for args in (['marketplace', 'add', str(built)], ['add', 'goal-loop@goal-loop-local']):
                subprocess.run(['codex', 'plugin', *args], cwd=root, env=env, capture_output=True, check=True)
            version = json.loads((plugin/'.codex-plugin/plugin.json').read_text())['version']
            installed = config/'plugins/cache/goal-loop-local/goal-loop'/version
            self.assertTrue((installed/'skills/goal-loop/SKILL.md').is_file())
            if sys.platform == 'darwin':
                script = installed/'runtime/scripts/goal_runner.py'
                probe = [sys.executable, '-IB', '-c',
                         'import runpy, sys; print(runpy.run_path(sys.argv[1])["boot_identity"]())', str(script)]
                native_id = subprocess.check_output(probe, cwd=root, env=env)
                sandbox_id = subprocess.check_output(['codex', 'sandbox', '--', *probe], cwd=root, env=env)
                self.assertEqual(native_id, sandbox_id)


if __name__ == '__main__':
    unittest.main()
