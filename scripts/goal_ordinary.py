"""Narrow, advisory handoffs for an ordinary controller. Never execute or authorize tools."""
from pathlib import Path
import re
import shlex
import sys


def draft_example(request, initial, *, staged_only=False):
    """A literal project check for the template. Never select checks for execution."""
    literal = (r'(`?)((?:python(?:3(?:\.\d+)?)?|node|ruby|perl|php|bash|sh)'
               r'(?: -[BISEs]+)* [\w./-]+\w)\1')
    start = r'(?:^|[.!?。！？\n]\s*)'
    matches = re.findall(start+r'(?:verify with |test with |验收命令[为是：:]\s*)'
                         + literal + r'(?=\.(?:\s|$)|。|\n|$)', request, re.I)
    # A required pre/post check is also a literal example. A standalone
    # instruction to run a program need not be a check at all.
    if staged_only and matches:
        return
    introduction = r'(?:'+start+r'(?:run|execute) |' \
                   r'\b(?:registered|original|baseline|acceptance|frozen) (?:check|command):? )'
    stages = (r'(?= before (?:editing|making changes|the (?:edit|change|repair)|(?:any |all )?(?:edits|changes))'
              r' and (?:again )?after\b)')
    matches += re.findall(introduction+literal+stages, request, re.I)
    if len(matches) != 1:
        return
    command = matches[0][1]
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


def reviewed_check(view, rows, criterion):
    """Only the current native verification of a single revision can justify a hint."""
    checks = [r for r in rows if r.get('type') == 'original-check']
    if len(checks) != 1 or view.get('next') != 'review-and-submit-close' or view.get('pending'):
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
    return (len(argv) in (6, 7) and argv[:2] == expected[:2] and argv[3:6] == expected[3:]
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
        return all(stdin_sample(part, names) for part in groups)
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


def next_action(view):
    """Only suggest an action available on the currently compiled map."""
    if view.get('paused') or view.get('expired') or view.get('iteration_budget', {}).get('exhausted'):
        return
    if view.get('execution_route', {}).get('action')=='wait':
        return
    step = view.get('next')
    if view.get('evidence_gap'):
        return view['evidence_gap']['instruction']
    if view.get('next_command'):
        return 'Run the current delivery command on its own.\n'+view['next_command']
    if step in ('implement-or-dispatch', 'review-and-close-iteration') and view.get('verify_current'):
        return 'Run the original verification on the saved revision first.\n'+view['verify_current']
    if step == 'review-and-submit-close' and not view.get('pending'):
        ready = view.get('submissions', {}).get('deliver', {}).get('ready_command')
        if ready:
            return ('The independent review passed. If no defect remains, submit this revision to the Gate.\n'
                    +ready)
    if step == 'review-and-submit-close' and view.get('pending'):
        return 'Check the completed items and mark only those [x] in .goal/work-plan.md. Follow the edit handoff.'
    if step in ('repair-open-check', 'change-approach-on-open-check', 'diagnose-one-open-check'):
        checks = (view.get('loop_feedback') or {}).get('open_checks', [])
        return ('Use the saved results for '+', '.join(checks)+' to make the next scoped repair. '
                'Run the original verification on the next required revision.\n'+view['verify_current']
                if checks and view.get('verify_current') else None)
    if step != 'review-remaining-criteria-and-close':
        return
    if view.get('pending'):
        return 'Check the completed items and mark only those [x] in .goal/work-plan.md. Follow the edit handoff.'
    review = view.get('submissions', {}).get('close', {}).get('review', {})
    if review.get('prepare_command'):
        return 'Prepare the independent coverage review and use the returned ticket.\n'+review['prepare_command']
