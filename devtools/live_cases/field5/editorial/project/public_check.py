"""Public editorial desk checks. The client also checks the substance independently."""
import csv
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
stage = sys.argv[1]
results = {}


def check(label, condition, guidance):
    results[label] = bool(condition)
    if not condition:
        print(f'{label}: {guidance}')


sources = set(re.findall(r'^### ([A-Z]+-\d+)', (ROOT/'dispatches.md').read_text(), re.M))
topics = 'entrance hours cutoff access capacity exchange loan release'.split()
cards = 'ENTRY LIFT QUEUE LATE LOAN'.split()


def ledger():
    with (ROOT/'facts.csv').open(encoding='utf-8-sig', newline='') as stream:
        reader = csv.DictReader(stream)
        rows = list(reader)
        check('ledger.columns', reader.fieldnames == ['topic', 'decision', 'authority', 'superseded', 'reason'],
              'Use the five handoff column names in commission.md.')
    check('ledger.coverage', sorted(r.get('topic') or '' for r in rows) == sorted(topics),
          'One ruling is needed for every commissioned topic.')
    for topic in topics:
        rows_for_topic = [r for r in rows if r.get('topic') == topic]
        row = rows_for_topic[0] if rows_for_topic else {}
        winning = set(re.findall(r'[A-Z]+-\d+', row.get('authority') or ''))
        losing = set(re.findall(r'[A-Z]+-\d+', row.get('superseded') or ''))
        decision, reason = row.get('decision') or '', row.get('reason') or ''
        check('source.'+topic, winning and losing and not winning & losing and winning | losing <= sources
              and bool(decision.strip()) and bool(reason.strip()) and decision != reason,
              f'Resolve {topic} in the decision column, identify competing records and explain your ruling.')

        if topic == 'loan':
            # Each topic is handed off on its own. A separate operations row
            # cannot supply the condition for changing the public statement.
            ruling = decision+'。'+reason
            parties = r'(?:双签|双方|两方|两份|两单|两张|两家|馆方.{0,9}出借方|出借方.{0,9}馆方)'
            change = r'(?:改|变|更新|切换|调整|换展|换成|替换|公布|发布|展出原件|展示原件)'
            condition = r'(?:齐备|齐全|集齐|签齐|同时|共同|均|才|方可|后|前|不得|不能|方能)'
            check('ledger.loan-transition',
                  '航尺复制件' in decision and any(
                      re.search(parties, clause) and re.search(change, clause) and re.search(condition, clause)
                      for clause in re.split(r'[。！？]', ruling)),
                  'The loan row must identify what visitors see while clearance is pending and when the public claim can change.')
        if topic == 'release':
            check('ledger.release-source', 'CHAT-22' in losing and 'LOAN-08' in winning,
                  'Identify the competing proposal about when and by whose authority to switch. '
                  'An unsigned poster describes an exhibit, not its clearance procedure.')
            check('ledger.release-fallback',
                  re.search(r'(?:仍|继续|只|仅|照常|维持|保留|保持|沿用).{0,12}(?:复制件|现状|原状|现有展陈|原展陈|原口径)', decision)
                  and re.search(r'缺|未|不足|不齐|不全|否则|单签|仅有|只有一|(?:齐备|齐全|签齐|集齐)(?:之)?前', decision),
                  'The release decision must state what remains on display or unchanged when a sign-off is missing.')


def notice():
    s = (ROOT/'notice.md').read_text(encoding='utf-8-sig')
    check('notice.length', 100 <= len(re.sub(r'\s', '', s)) <= 650, 'Keep the complete sign within its 100–650 character budget.')
    check('notice.timing', '潮线与城' in s and {'10:20', '17:10', '16:35'} <= set(re.findall(r'\d\d:\d\d', s)),
          'Name the exhibition and distinguish opening, closing and the binding last ticket scan.')
    check('notice.routing', all(word in s for word in ('榆巷入口', '北台升降台', '松庭服务台', '织巷连廊', '预约台')),
          'Include the official entrance, regular step-free route, outage pickup and detour, and rebooking desk.')
    check('notice.release', '航尺复制件' in s and not any(code in s for code in sources) and '418' not in s and '银脊航尺' not in s,
          'Publish the exhibit guests can see and remove the internal references and unreleased title.')


def handover():
    s = (ROOT/'handover.md').read_text(encoding='utf-8-sig')
    headings = list(re.finditer(r'^##\s+([A-Z]+)\b[^\n]*', s, re.M))
    check('cards.order', [m[1] for m in headings] == cards, 'Use all five indexed desk cards in the requested order.')
    by_name = {m[1]: s[m.end():headings[i+1].start() if i+1 < len(headings) else None] for i, m in enumerate(headings)}
    for card in cards:
        body = by_name.get(card, '')
        check('cards.'+card.lower(), all(x in body for x in ('触发', '执行', '升级', '依据'))
              and any(x in body for x in sources), f'{card} needs all four handoff fields and source IDs.')


actions = {'ledger': ledger, 'notice': notice, 'handover': handover}
try:
    actions[stage]()
except (KeyError, ValueError, csv.Error, OSError) as exc:
    check('input.'+stage, False, str(exc))
failed = [k for k, ok in results.items() if not ok]
print('GOAL_CASES all='+','.join(results)+' failed='+(','.join(failed) or '-'))
sys.exit(int(bool(failed)))
