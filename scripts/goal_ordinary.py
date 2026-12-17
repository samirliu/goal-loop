"""Narrow, advisory handoffs for an ordinary controller. Never execute or authorize tools."""
from pathlib import Path
import importlib.util
import json
import re
import shlex
import sys

_spec = importlib.util.spec_from_file_location('projection_feedback', Path(__file__).with_name('goal_feedback.py'))
feedback = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(feedback)


# Advisory presentation only. A trial can select a short ordered list of
# existing fragments for one condition. Never interpret model-authored code.
ADVICE = json.loads((Path(__file__).resolve().parents[1]/'assets/ordinary-advice.json').read_bytes())


def entry_advice(initial, *, supplied=False):
    """Put selected, applicable steps first without dropping the original map."""
    fragments = {
        'read-source': 'Use Read on the named project input before exploring the ledger.',
        'skip-ledger': 'The ledger exists. Its directory listing is unnecessary for drafting.',
        'read-plan': 'Read the existing .goal/work-plan.md alongside the project inputs before writing it.',
        'edit-plan': 'Edit the existing plan in place after reading it.',
        'check-shape': 'Each mechanical AC needs one check command and ends with | expected: exit=0.',
        'separate-judgment': 'Put the rubric before the evidence command and end a judgment AC with | expected: judged.',
    }
    keys = [*ADVICE['plan-before-read']]
    if initial:
        keys.extend(ADVICE['entry-detour'])
    if not supplied:
        keys.extend(ADVICE['stamp-shape'])
    return ''.join(fragments[key]+' ' for key in keys)


def repeat_advice(route):
    """Only supplement a diagnosis the controller already selected."""
    if route.get('reason_code') != 'repeat-unchanged' or route.get('mode') != 'diagnostic':
        return ''
    fragments = {
        'reuse-result': 'Use the current failed observation before repeating the same check.',
        'change-input': 'Identify the changed premise or artifact before the next verification.',
    }
    return ''.join(' '+fragments[key] for key in ADVICE['repeat-check'])


def controller_view(invitation):
    """Omit redundant copies on a fresh native review. Never change the worker's assignment."""
    fragments = ADVICE['review-handoff'] or ADVICE['review-copy']
    if (not fragments or 'state' in invitation or 'spawn_message' in invitation
            or not all(invitation.get(k) for k in ('controller_action', 'header', 'role', 'prompt', 'ready_command'))
            or not invitation['prompt'].startswith(invitation['header']+'\n')):
        return invitation
    omit = {'reader-brief': 'prompt', 'reader-evidence': 'prompt', 'reader-command': 'ready_command'}
    hidden = {omit[key] for key in fragments}
    return {k: v for k, v in invitation.items() if k not in hidden}


def standalone_words(literal):
    """Recognize one shell call, including the emitted quoted JSON close body."""
    line, newline, body = literal.strip().partition('\n')
    if newline:
        heredoc = re.fullmatch(r"(.+ close (?:--auto )?--input -) <<'([A-Za-z_]\w*)'", line)
        if not heredoc or not body.endswith('\n'+heredoc[2]):
            return []
        if not isinstance(json.loads(body[:-(len(heredoc[2])+1)]),dict):
            return []
        line = heredoc[1]
    tokens = shlex.shlex(line, posix=True, punctuation_chars=True)
    tokens.whitespace_split = True
    tokens.commenters = ''
    args = list(tokens)
    if any(re.fullmatch(r'[;&|()<>]+', a) for a in args):
        return []
    if ('$' in line or chr(96) in line) and shlex.join(args) != line:
        return []
    return args


def final_close(literal):
    """Parse the mapped stdin claim without interpreting the JSON body as shell words."""
    line, newline, body = literal.strip().partition('\n')
    if not newline or ' close ' not in line:
        return []
    try:
        args = standalone_words(literal)
        if (len(args) in (9,10) and args[1] == '-I' and args[3] == 'submit'
                and re.fullmatch('[0-9a-f]{64}', args[5])
                and args[6:] in (['close','--input','-'], ['close','--auto','--input','-'])
                and shlex.join(args) == line.rpartition(" <<'")[0]
                and json.loads(body.rpartition('\n')[0]).get('exit_signal') == 'yes'):
            return args
    except (ValueError, RecursionError):
        pass
    return []


def user_instruction(request):
    return re.sub(r'^\s*(?:/(?:goal-loop-host:)?goal-loop|\$(?:goal-loop:)?goal-loop)\s+', '', request)


def forbids_ledger(request):
    """A literal blanket prohibition conflicts even with creating .goal.

    Do not infer this from a protected input, a quoted example or a read-only
    phase. Unstructured restrictions still belong to the original review.
    """
    return bool(re.search(
        r'(?:^|[。！？.!?\n]\s*|(?:只读(?:检查|核对)?|read.only)[,，:：]\s*)'
        r'(?:(?:请)?(?:不得|不要|禁止|不允许)(?:写入?|创建|修改)(?:任何)?文件'
        r'|(?:do not|never|don[’\x27]t) (?:write(?: to)?|create|modify) (?:any )?files?)'
        r'(?=\s*(?:$|[。！？.!?\n]))', user_instruction(request).strip(), re.I))


def ledger_conflict():
    message = ('Read-only objective conflicts with the required .goal ledger. '
               'No goal was started. The requested files were not changed.')
    return dict(decision='block', reason=message, systemMessage=message)


def sole_output(request):
    """Recognize one unambiguous, whole-sentence write restriction, never an example."""
    text = user_instruction(request).strip()
    if any(marker in text.lower() for marker in ('except ', 'unless ', 'example:', '例如', '除外', '除非', '~~~', chr(96)*3)):
        return None
    name = r'([\w-]+(?:[./][\w-]+)+)'
    sentences = re.split(r'(?<=[.?!])\s+|[。！？\n]+', text)
    matches = []
    for line in sentences:
        sentence = line.strip().rstrip('.!?')
        for pattern in (r'only '+name+r' may be (?:edited|modified|changed|written)',
                        r'(?:please )?only (?:edit|modify|change|write) '+name,
                        r'(?:please )?(?:edit|modify|change|write) only '+name,
                        r'(?:请)?(?:只允许|仅允许|只能|仅可)(?:修改|编辑|写入)\s*'+name):
            if match := re.fullmatch(pattern, sentence, re.I):
                matches.append(match[1])
    return matches[0] if len(matches) == 1 else None


def forbidden_before(request):
    """Only an explicit, direct prohibition, never a quoted example."""
    request = user_instruction(request)
    start = r'(?:^|[.!?。！？\n]\s*)'
    cmd = r'`?((?:python[\d.]*|node|ruby|perl|php|bash|sh)(?: -[BISEs]+)* [\w./-]+\w)`?'
    patterns = [
        start+r'(?:do not|don[’\']t|never) (?:run|execute) (?:the (?:original )?check )?'+cmd+r' before (?:editing|making changes|any edits)\b',
        start+r'(?:before editing,? (?:do not|never) run |(?:请勿在修改前|(?:请)?修改前(?:不要|禁止|不允许|请勿))(?:运行|执行)\s*)'+cmd+r'(?=[。.!\n]|$)']
    return {c for pattern in patterns for c in re.findall(pattern, request, re.I)}


def draft_example(request, initial, *, staged_only=False):
    """A literal project check for the template. Never select checks for execution."""
    request = user_instruction(request)
    literal = (r'(`?)((?:python(?:3(?:\.\d+)?)?|node|ruby|perl|php|bash|sh)'
               r'(?: -[BISEs]+)* [\w./-]+\w)\1')
    start = r'(?:^|[.!?。！？\n]\s*)'
    matches = re.findall(start+r'(?:verify with |test with |验收命令(?:[为是][：:]?|[：:])\s*)'
                         + literal + r'(?=\.(?:\s|$)|。|\n|$)', request, re.I)
    # A required pre/post check is also a literal example. A standalone
    # instruction to run a program need not be a check at all.
    if staged_only and matches:
        if len(matches) != 1 or not re.search(
                re.escape(matches[0][1])+r'`?[。.]\s*(?:请)?在?修改前和修复后各(?:跑|运行|执行)一次(?:。|$)', request):
            return
    introduction = r'(?:'+start+r'(?:run|execute) |' \
                   +start+r'(?:(?:we need a |run the )?(?:registered|original|baseline|acceptance|frozen) (?:check|command):? ))'
    stages = (r'(?= before (?:editing|making changes|the (?:edit|change|repair)|(?:any |all )?(?:edits|changes))'
              r' and (?:again )?after\b)')
    matches += re.findall(introduction+literal+stages, request, re.I)
    matches += re.findall(start+r'before editing,? (?:run|execute) '+literal+
                          r'\.\s*run it again after\b', request, re.I)
    matches += re.findall(start+r'(?:请)?修改前和修复后各(?:运行|执行|跑)一次\s*'+literal+
                          r'(?=。|$)', request)
    # Bind the command to the explicit pre-edit checkpoint. A later mention
    # of an unrelated starting version is insufficient.
    required = (r"(?:use|(?:the )?(?:client|user|team|operations|owner|reviewer) requires) "
                r"the (?:goal['’]s )?(?:full )?original verification of ")
    baseline = (r'the (?:as[- ]received|initial|original) [\w-]+ before editing'
                r'(?:,? then | and (?:again )?after )')
    sequence = (r'(?= on (?:' + baseline + r'|(?:\d+|[a-z]+) saved versions\.\s*'
                r'(?:check|verify|test) ' + baseline + r'))')
    matches += re.findall(start + required + literal + sequence, request, re.I)
    # A required starting snapshot plus one check for every version has the
    # same entry obligation as an explicit before-and-after instruction.
    if re.search(r'\b(?:as received|initial(?: version)?|original(?: version)?|baseline) before (?:any |the )?(?:edit|change)', request, re.I):
        matches += re.findall(start+r'(?:record|verify|check|validate) (?:each|every) (?:version|stage|revision) '
                              r'[^.!?\n]{0,100}?(?:using|with|via|verification of|by running) '+literal+
                              r'(?= before (?:editing|changing|the next)\b|[.!?\n]|$)', request, re.I)
    if re.search(start+r'(?:verify|check|test) (?:as received|the (?:initial|original) version) '
                 r'before (?:any )?(?:edits|changes|editing)\b', request, re.I):
        matches += re.findall(start+r'use the (?:(?:original|registered|full) ){0,3}verification of '+literal+
                              r' on (?:each|every) (?:saved )?(?:snapshot|version|revision|stage)'
                              r'(?= before\b|[.!?\n]|$)', request, re.I)
    # A mandatory initial snapshot and an exact check on every snapshot
    # together establish a pre-edit obligation. Neither one alone does.
    if re.search(start+r'(?:(?:we |I |the (?:\w+ ){1,3})(?:needs?|requires?) |(?:record|take|verify) )'
                 r'(?:a |an )?(?:verified )?initial snapshot before (?:edits|editing)\b', request, re.I):
        matches += re.findall(start+r'run (?:the (?:full )?(?:(?:registered|original) )?check )?'
                              +literal+r' on (?:each|every) snapshot(?=\.|\n|$)', request, re.I)
    if len(matches) != 1:
        return
    command = matches[0][1]
    if command in forbidden_before(request):
        return
    words = command.split()
    if (not re.fullmatch('[a-f0-9]{64}', initial.get(words[-1]) or '')
            or words[-1].startswith(('/', '-')) or '..' in Path(words[-1]).parts):
        return
    return command


def named_check(state, request):
    """Match literal user-supplied checks in the approved contract, for guidance only."""
    contract = state/'goal.md'
    if contract.is_symlink() or not contract.is_file():
        return False
    text = contract.read_text()
    if not re.search(r'^approved: [0-9a-f]{6,}', text, re.M):
        return False
    commands = re.findall(r'^- AC-\d+\s*\|[^\n]*?\|\s*check:\s*`([^`\n]+)`', text, re.M)
    return any(' ' in command and re.search(r'(?<![\w./-])'+re.escape(command)+r'(?=[`.,!?。，！；\n]|$)', request)
               for command in commands)


def verification(root, run):
    return shlex.join([sys.executable, '-I', str(Path(__file__).with_name('goal_context.py').resolve()),
                       'verify', str(root), run])


def single_check(request, initial, command):
    """Exclude staged, repeated and explicitly separate instructions from the late hint."""
    return (request.count(command) == 1 and draft_example(request, initial) == command
            and not re.search(r'\b(?:again|twice|repeat\w*|rerun\w*|before|after|baseline|stages?|'
                              r'separate\w*|standalone|(?:each|every) (?:time|edit|change|step|revision))\b|'
                              r'再[次跑做]|重复|分别|单独|阶段|每次|复[跑验测]|之后',
                              request, re.I))


def current_pass(view, rows, criterion):
    """Only a complete current native verdict can replace a redundant optional check."""
    if (not feedback.selected(view, 'review','request-review','account','submit')
            or view.get('evidence_gap') or view.get('next') not in
            ('review-and-submit-close', 'review-remaining-criteria-and-close') or not rows):
        return False
    row = rows[-1]
    return bool(row.get('type') == 'original-check' and row.get('native_call')
                and row.get('artifact') and row['artifact'] == view['binding']['artifact']
                and criterion in row['checks'] and row['checks'] == row['observation']
                and (row.get('details') or {}).get(criterion, {}).get('exit') == 0)


def reviewed_check(view, rows, criterion):
    """Only the current native verification of a single revision can justify a hint."""
    checks = [r for r in rows if r.get('type') == 'original-check']
    if (len(checks) != 1 or not feedback.selected(view, 'account', 'submit')
            or view.get('next') != 'review-and-submit-close' or view.get('pending') or view.get('evidence_gap')):
        return False
    row = checks[0]
    return (bool(row.get('native_call')) and row['artifact'] == view['binding']['artifact']
            and row['checks'] == row['observation'] == [criterion]
            and (row.get('details') or {}).get(criterion, {}).get('exit') == 0)


def loop_parts(words):
    """Recognize a single shell for loop, without expanding variables or evaluating it."""
    if (len(words) < 10 or words[0] != 'for' or not re.fullmatch('[a-zA-Z_][a-zA-Z_0-9]*', words[1])
            or words[2] != 'in' or words[-2:] != [';', 'done']):
        return
    end = words.index(';')
    if end <= 3 or words[end+1] != 'do':
        return
    return '$'+words[1], words[3:end], words[end+2:-2]


def ledger_listing(root, words):
    """Read-only loops over the project ledger's Markdown files during setup."""
    if 'for' not in words:
        return False
    index = words.index('for')
    prefix, loop = words[:index], loop_parts(words[index:])
    separators = (';', '&&')
    if prefix and (prefix[-1] not in separators or prefix[0] != 'ls' or len(prefix) < 3):
        return False
    if prefix:
        end = next(i for i, word in enumerate(prefix) if word in separators)
        rest = prefix[end+1:]
        if (end < 2 or (root/prefix[end-1]).resolve() != root/'.goal'
                or not all(re.fullmatch('-[la]+', arg) for arg in prefix[1:end-1])
                or rest and not (len(rest) == 3 and rest[0] == 'echo' and re.fullmatch(r'[ =-]+', rest[1]))):
            return False
    if not loop:
        return False
    var, inputs, body = loop
    if len(inputs) != 1 or (root/inputs[0]).resolve() != root/'.goal/*.md':
        return False
    if len(body) == 5 and body[0] == 'echo' and body[2] == ';' and body[1].strip(' =-') == var:
        body = body[3:]
    return body == ['cat', var]


def shell_words(command):
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ''
    return list(lexer)


def ledger_probe(root, command, words=None):
    """Identify a redundant read-only ledger listing, including the initial shell call."""
    if not isinstance(command, str) or '.goal' not in command or '\n' in command:
        return False
    if words is None:
        try:
            words = shell_words(command)
        except ValueError:
            return False
    if 'for' in words:
        return ledger_listing(root, words)
    if words and words[0] == 'cat' and not any(word in (';', '&&', '|', '||') for word in words):
        return False
    return (bool(words) and words[0] in ('ls', 'cat', 'head', 'tail', 'find', 'pwd')
            and not re.search(r'[$\x60]', command)
            and not any(word in ('-exec', '-execdir', '-ok', '-okdir', '-delete', '-fprint', '-fprintf', '-fls')
                        for word in words)
            and not re.search(r'[<>]|(?<!&)&(?!&)', re.sub(r'(?<!\S)2>/dev/null(?=[ \t;|&]|$)', '', command))
            and all(word in ('pwd', 'ls', 'cat', 'head', 'tail', 'find', 'grep', 'echo', 'rg')
                    for i, word in enumerate(words) if not i or words[i-1] in (';', '&&', '|', '||'))
            and any('.goal' in Path(word).parts and '..' not in Path(word).parts
                    and (root/word).resolve().is_relative_to(root/'.goal') for word in words))


def local_checker(root, request, target):
    path = root/target
    return (path.name not in request and path.is_relative_to(root) and path.resolve() == path
            and path.is_file() and (path.is_relative_to(root/'.goal/checks')
            or bool(re.fullmatch(r'(?:check|verify|audit|test)[\w.-]*\.(?:py|js|[mc]js|rb)', path.name))))


def inventory_filter(words):
    """Only output filters with literal arguments, never extra commands or file operands."""
    if not words:
        return False
    if words[0] in ('head','tail'):
        return bool(re.fullmatch(r'(?:head|tail)(?: (?:-n )?-?\d+)?', ' '.join(words)))
    return (len(words) >= 2 and words[0] == 'grep'
            and all(re.fullmatch(r'-[iEF]+', flag) for flag in words[1:-1])
            and bool(re.fullmatch(r'[\w.-]+(?:\|[\w.-]+)*', words[-1])))


def package_discovery(package, words):
    """A read-only search confined to the installed plugin, including after cd."""
    if words[-3:] == ['2', '>', '/dev/null']:
        words = words[:-3]
    if not words or len(words) > 128 or any(re.search(r'[<>$\x60]', w) for w in words):
        return False
    directory = None
    found = False
    step = []
    for word in [*words, ';']:
        if word not in (';', '&&', '|'):
            step.append(word)
            continue
        if not step or step[0] not in ('cd','ls','cat','head','tail','grep','rg','pwd','echo'):
            return False
        if step[0] == 'cd':
            if len(step) != 2 or word == '|':
                return False
            directory = Path(step[1])
        for arg in step[1:]:
            if arg.startswith('-') or step[0] == 'echo':
                continue
            path = Path(arg)
            if '..' in path.parts:
                return False
            if not path.is_absolute():
                if directory is None:
                    # A pattern can precede an absolute path, but an ordinary
                    # relative project listing must stay with the host.
                    if step[0] not in ('rg','grep','head','tail'):
                        return False
                    continue
                path = directory/path
            if not path.is_relative_to(package):
                return False
            found = True
        step = []
    return found


def python_inventory(program):
    """Recognize import metadata queries without importing the requested modules."""
    import ast
    try:
        tree = ast.parse(program)
    except (ValueError, SyntaxError, RecursionError):
        return False
    if not tree.body or not isinstance(tree.body[0], (ast.Import, ast.ImportFrom)):
        return False
    metadata = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            if node.attr not in ('__file__','__version__','version','executable','util','find_spec'):
                return False
            metadata = True
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in ('print','bool'):
                continue
            if not isinstance(node.func, ast.Attribute) or node.func.attr != 'find_spec':
                return False
        elif isinstance(node, ast.comprehension):
            if (node.is_async or not isinstance(node.target, ast.Name) or not isinstance(node.iter, ast.List)
                    or not all(isinstance(v,ast.Constant) and isinstance(v.value,str) for v in node.iter.elts)):
                return False
        elif not isinstance(node,(ast.Module,ast.Import,ast.ImportFrom,ast.alias,ast.Expr,ast.Name,
                                  ast.Load,ast.Constant,ast.Compare,ast.Is,ast.IsNot,
                                  ast.Store,ast.ListComp,ast.List)):
            return False
    return metadata


def external_listing(root, request, words):
    """A directory inventory outside the project. Don't read or expand any listing."""
    if not words or words[0] != 'ls':
        return False
    found = False
    for arg in words[1:]:
        if re.fullmatch(r'-[a-zA-Z0-9]+|--', arg):
            continue
        if not re.fullmatch(r'(?:/|~/(?:\.cache|Library/Caches)/)(?:[\w. @+-]+/)*[\w. @+*-]*',arg):
            return False
        path = Path(arg).expanduser()
        if ('..' in path.parts or path.is_relative_to(root) or arg in request
                or '*' in arg and (root.is_relative_to(path.parent) or str(path.parent) in request)):
            return False
        found = True
    return found


def optional_preflight(root, request, command, *, repeated=False, drafted=False):
    """Recognize optional probes before approval. Never grant them permission."""
    if (not command or command in request or '\n' in command
            or re.search(r'\b(?:install|versions?|environment|inventory|dependencies|diagnose|setup|checksum|hash|calendar|baseline|before|shell)\b|安装|版本|依赖|环境|哈希|日历|基线|修改前', request, re.I)):
        return False
    # Tokenize quoted inline programs as single arguments. Never run them or
    # mistake a semicolon in a Python import probe for a new shell command.
    if re.search(r'[$\x60]',command) or len(command) > 4096:
        return False
    try:
        tokens = shell_words(re.sub(r' 2>(?:&1|/dev/null)(?=\s|;|$)', '', command))
    except ValueError:
        return False
    # After repeated setup detours, a module lookup in a standalone inline
    # program can earn the last reminder. This says nothing about its safety.
    if (repeated and len(tokens) == 3 and tokens[:2] == ['node','-e']
            and re.search(r'\brequire\.resolve\s*\(',tokens[2])):
        return True
    # A caller may quote the path and select a named subtest. Do not absorb
    # arbitrary options, file operands, redirects or additional commands.
    # Once a draft exists only exact contract commands can be redirected.
    if (not drafted and tokens and (tokens[0] == sys.executable or
            (Path(tokens[0]).name in ('python','python3','node','ruby') and
             ('/' not in tokens[0] or Path(tokens[0]).is_absolute())))):
        args = tokens[1:]
        while args and re.fullmatch('-[BISEs]+',args[0]):
            args = args[1:]
        if (len(args) in (1,2) and re.fullmatch(r'[\w./ -]+',args[0]) and not args[0].startswith('-')
                and (len(args) == 1 or re.fullmatch(r'--self-?test|[a-zA-Z_]\w*',args[1]))
                and local_checker(root, request, args[0])):
            return True
    parts = [[]]
    for token in tokens:
        if token in (';', '&&'):
            parts.append([])
        else:
            parts[-1].append(token)
    # Presentation may add headings between probes. Count only queries, and
    # reject redirects or unknown operators rather than stripping their effects.
    parts = [p for p in parts if not (p and p[0] in ('echo','printf')
             and all(re.fullmatch(r'[\w .:=/%-]*', arg) for arg in p[1:]))]
    if not 1 <= len(parts) <= 8:
        return False
    inventory = False
    for words in parts:
        while '|' in words:
            pipe = len(words)-1-words[::-1].index('|')
            if not inventory_filter(words[pipe+1:]):
                return False
            words = words[:pipe]
        if not words:
            return False
        part = ' '.join(words)
        if re.fullmatch(r'(?:which|command -v)(?: [\w.-]+)+', part):
            inventory = True
            continue
        if words[0] in ('node','python','python3','ruby','php',sys.executable) and words[1:] in (['--version'],['-V']):
            inventory = True
            continue
        if words == ['node','-e','console.log(process.version)']:
            continue
        if (len(words) >= 3 and words[0] in ('python','python3',sys.executable) and words[-2] == '-c'
                and all(re.fullmatch(r'-[BISEs]+', w) for w in words[1:-2]) and python_inventory(words[-1])):
            inventory = True
            continue
        if words in (['npm','ls','-g'],['npm','ls','-g','--depth=0']):
            continue
        if external_listing(root, request, words):
            continue
        if len(words)==6 and re.fullmatch(r'date -j -f [%Ymd-]+ [\d-]+ [+%YmdA -]+', part):
            continue
        if match := re.fullmatch(r'shasum -a 256 ([\w./-]+)', part):
            path = root / match[1]
            if path.is_relative_to(root) and path.resolve() == path and path.is_file():
                continue
        return False
    return len(parts) > 1 or inventory


def runtime_inventory(root, request, command):
    """Offer a project check instead of an optional, literal toolchain inventory."""
    if '--version' not in command or '\n' in command or command in request:
        return False
    if re.search(r'\b(?:install|versions?|environment|inventory|dependencies|diagnose|setup)\b|安装|版本|依赖|环境', request, re.I):
        return False
    version = external = False
    for part in command.split(';'):
        part = part.strip()
        if part in ('echo', 'echo ---', 'echo "---"', "echo '---'"):
            continue
        if re.fullmatch(r'(?:node|python3?|ruby|php) --version', part):
            version = True
            continue
        listing = re.fullmatch(r'ls (?:-[al1]+ )?([\w./@+-]+)(?: 2>/dev/null)?(?: \| head(?: -\d+)?)?', part)
        if not listing:
            return False
        path = Path(listing[1])
        if '..' in path.parts or listing[1] in request:
            return False
        if root/path in (root, root/'.goal'):
            continue
        if not path.is_absolute() or path.is_relative_to(root):
            return False
        external = True
    if not version or not external:
        return False
    return any(draft_checker_probe(root, request, cmd) for cmd in
               re.findall(r'\b(?:python3?|node|ruby|sh|bash) (?:-[BISEs]+ )*[\w./-]+\.\w+', request))


def draft_checker_probe(root, request, command):
    """A literal project checker for which the draft can supply the next step."""
    if not re.search(r'\b(?:check\w*|verif\w*|test\w*|acceptance)\b|验收|验证|检查', request, re.I):
        return False
    match = re.fullmatch(
        r'(?:python3?(?:\.\d+)?|node|ruby|sh|bash) (?:-[BISEs]+ )*'
        r'((?:[\w.-]+/)*(?:[\w.-]+_)?(?:check|test|verify|audit)[\w.-]*\.(?:py|js|mjs|rb|sh))(?: [\w.-]+)*',
        command, re.I)
    if not match or shlex.join(shell_words(command)) != command:
        return False
    candidate = root/match[1]
    return candidate.is_file() and candidate.resolve() == candidate and candidate.is_relative_to(root) and '..' not in candidate.parts


def draft_probe(command, example):
    """An inline experiment with the same interpreter, optionally after its version query."""
    interpreter = example.split()[0]
    args = shell_words(command)
    while ';' in args:
        end = args.index(';')
        if args[:end] not in (['which', interpreter], [interpreter, '-V'], [interpreter, '--version']):
            return False
        args = args[end+1:]
    return (len(args) >= 3 and args[0] == interpreter and args[-2] in ('-c', '-e', '--eval')
            and all(re.fullmatch('-[BISEs]+', opt) for opt in args[1:-2]))


def noncanonical_path(root, run, argv):
    """A relative traversal to a missing or equivalent verifier, never another existing script."""
    expected = shlex.split(verification(root, run))
    if argv[-1:] == ['2>&1']:
        argv = argv[:-1]
    if len(argv) not in (6,7) or argv[:2]!=expected[:2] or argv[3:5]!=expected[3:5]:
        return False
    actual = (root/argv[2]).resolve()
    if (actual.name=='goal_context.py' and actual.parent.name=='scripts'
            and '..' in Path(argv[2]).parts and not actual.is_relative_to(root)
            and (actual.parent.parent/'assets/install-files.json').is_file()
            and actual.is_file() and actual.stat().st_size==Path(expected[2]).stat().st_size
            and actual.read_bytes()==Path(expected[2]).read_bytes()
            and re.fullmatch(r'[0-9a-f]{32,128}',argv[5]) and argv[6:] in ([],['--auto'])):
        return True
    return (argv[5]==run
            and argv[6:] in ([], ['--auto']) and argv[2] != expected[2]
            and Path(argv[2]).name == 'goal_context.py' and '..' in Path(argv[2]).parts
            and (not (root/argv[2]).exists() or (root/argv[2]).resolve() == Path(expected[2])))


def sample(root, command, target):
    """All parts must be simple examples of the same deliverable, with no other commands."""
    if any(s in command for s in ('$(', '`')):
        return False
    names = (target, './'+target, str(root/target))
    if '\n' in command and '<<' in command.split('\n', 1)[0]:
        # Quoted delimiters only. Do not swallow trailing shell operations.
        first, *body = command.rstrip('\n').split('\n')
        doc = re.fullmatch(r"""(.+?)\s*<<\s*(['"])(\w+)\2""", first)
        if not doc or not body or body[-1] != doc[3] or doc[3] in body[:-1]:
            return False
        argv = shell_words(doc[1])
        if script_invocation(argv, names):
            return True
        return (len(argv) >= 2 and re.fullmatch(r'python(?:3(?:\.\d+)?)?', Path(argv[0]).name) is not None
                and argv[-1] == '-' and all(re.fullmatch('-[BISEs]+', opt) for opt in argv[1:-1])
                and any(quote+name+quote in line for line in body[:-1]
                        for name in names for quote in ("'", '"')))
    sample_input = re.fullmatch(r"([^<>;&|\\\n]+)\s+<<<\s*'[^'\n]*'", command)
    if sample_input:
        return bool(script_invocation(shell_words(sample_input[1]), names))
    argv = shell_words(command)
    if argv[:2] == ['cd', str(root)] and argv[2:3] == ['&&']:
        argv = argv[3:]
    if not argv or any(a in ('||', '>', '>>', '<', '&', '<<') for a in argv):
        return False
    if loop := loop_parts(argv):
        var, inputs, body = loop
        if any(a in ('&&', '|') for a in inputs) or var not in body:
            return False
        # A label may precede the pipeline. No other commands or file destinations.
        if ';' in body:
            label = body[:body.index(';')]
            if not label or label[0] not in ('printf', 'echo') or any(a in ('&&', '|') for a in label):
                return False
            body = body[len(label)+1:]
        return not any(a in (';', '&&') for a in body) and stdin_sample(body, names)
    if argv[0] in ('echo', 'printf'):
        groups = [[]]
        for arg in argv:
            if arg in (';', '&&'):
                groups.append([])
            else:
                groups[-1].append(arg)
        # A bare echo between stdin examples (or at the end) prints a newline.
        # Do not accept labels, another destination, or a batch of just echoes.
        return stdin_sample(groups[0], names) and all(
            stdin_sample(part, names) or (part == ['echo'] and groups[i-1] != ['echo'])
            for i, part in enumerate(groups[1:], 1))
    if (len(argv) >= 3 and re.fullmatch(r'python(?:3(?:\.\d+)?)?|node|ruby|perl|php', Path(argv[0]).name)
            and all(re.fullmatch('-[BISEs]+', opt) for opt in argv[1:-2])
            and argv[-2] in ('-c', '-e', '-r', '--eval')):
        return any(quote+name+quote in argv[-1] for name in names for quote in ('"', "'"))
    return False


def script_invocation(argv, names):
    return (len(argv) >= 2 and argv[-1] in names
            and re.fullmatch(r'python(?:3(?:\.\d+)?)?|node|ruby|perl|php|bash|sh', Path(argv[0]).name)
            and all(re.fullmatch('-[BISEs]+', opt) for opt in argv[1:-1]))


def stdin_sample(argv, names):
    if argv and argv[0] in ('echo', 'printf') and argv.count('|') == 1:
        pipe = argv.index('|')
        return pipe >= 2 and script_invocation(argv[pipe+1:], names)
    return False


def next_action(view, *, review_only=False):
    """Only suggest an action available on the currently compiled map."""
    if view.get('paused') or view.get('expired') or view.get('iteration_budget', {}).get('exhausted'):
        return
    # A refused review can explain its own recovery. It must not echo a
    # worker instruction, expose a different gap or offer a delivery command.
    if review_only and any(view.get(k) for k in ('pending', 'collect_command', 'delegate_command', 'evidence_gap')):
        return
    plan = view.get('execution_route') or {}
    action = plan.get('action')
    if view.get('collect_command') and feedback.projected(view, 'collect'):
        return 'Collect the existing worker once. Do not relaunch or poll.\n'+view['collect_command']
    if view.get('delegate_command') and feedback.projected(view, 'delegate'):
        return 'Use the bound external worker for this decision.\n'+view['delegate_command']
    if action == 'report-gap' and feedback.current_plan(view) and view.get('evidence_gap'):
        return view['evidence_gap']['instruction']
    if not feedback.projected(view, action):
        return
    coverage = view.get('submissions', {}).get('close', {}).get('review', {}).get('coverage') or {}
    if action == 'repair-review' and coverage.get('status') not in ('failed','unverifiable'):
        return
    # A contradictory legacy display may suppress a command or a review-only
    # hint. It cannot select a new action or replace the current decision.
    if (action == 'implement' or review_only and action == 'repair-review') and (
            view.get('next') != feedback.ordinary_step(plan, dict(original_review=coverage))):
        return
    if action == 'repair-review' and coverage.get('status') == 'unverifiable':
        return ('Use the reviewer’s cited requirement to collect the missing original evidence. '
                'If it is unavailable, report that specific gap. Preserve the approved checks.')
    if action == 'repair-review' and coverage.get('status') == 'failed':
        return ('Repair the cited defect and run the original verification on the changed files. '
                'Keep the approved checks intact.')
    if review_only:
        return
    if action in ('submit','receipt') and view.get('next_command'):
        return 'Run the current delivery command on its own.\n'+view['next_command']
    if action == 'implement' and view.get('verify_current'):
        return 'Finish the authorized work, then run the original verification on the saved revision.\n'+view['verify_current']
    if action == 'verify' and view.get('verify_current'):
        return 'Run the original verification on the saved revision first.\n'+view['verify_current']
    if action == 'submit' and not view.get('pending'):
        ready = view.get('submissions', {}).get('deliver', {}).get('ready_command')
        if ready:
            return ('The independent review passed. If no defect remains, submit this revision to the Gate.\n'
                    +ready)
    if action == 'account' and view.get('pending'):
        return 'Check the completed items and mark only those [x] in .goal/work-plan.md. Follow the edit handoff.'
    if action in ('repair','diagnose','change-approach'):
        current = view.get('loop_feedback') or {}
        key = plan.get('target')
        if key not in current.get('open_checks', []) or not view.get('verify_current'):
            return
        focus = current.get('focus') or {}
        if plan.get('alignment') and (
                focus.get('criterion') != key or not (focus.get('example') or {}).get('contrast')):
            return
        hint = feedback.direction_hint(plan,focus) or current.get('instruction') or (
            focus.get('probe') if focus.get('criterion') == key else None)
        return ('Focus on '+key+'. '+(hint or 'Use the saved results to make the next scoped repair.')+
                ' Run the original verification on the next required revision.\n'+view['verify_current'])
    if action not in ('review','request-review'):
        return
    if view.get('pending'):
        return 'Check the completed items and mark only those [x] in .goal/work-plan.md. Follow the edit handoff.'
    review = view.get('submissions', {}).get('close', {}).get('review', {})
    if review.get('prepare_command'):
        return 'Prepare the independent coverage review and use the returned ticket.\n'+review['prepare_command']
