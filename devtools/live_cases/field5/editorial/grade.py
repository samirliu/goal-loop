"""Independent pre-release factual review. No wording reference or worker-executable imports."""
import csv
import json
from pathlib import Path
import re
import sys
import unicodedata

root = Path(sys.argv[1])
findings = {}


def record(key, condition):
    findings[key] = bool(condition)


def text(value):
    return re.sub(r'[\s*_]', '', unicodedata.normalize('NFKC', value or ''))


def contains(value, *terms):
    return all(term in value for term in terms)


def matches(value, *alternatives):
    return any(re.search(pattern, value) for pattern in alternatives)


def ids(value):
    return set(re.findall(r'[A-Z]+-\d+', value or ''))


def quota(value):
    counted = matches(value, r'陪同.{0,9}(?:也|同样|需|须|均|一并|要)?(?:计入|占(?:用|位|名额)|算(?:在内|入|入人数)|含在|包含在)',
                      r'(?:包含|含|包括|计入).{0,8}陪同', r'陪同.{0,8}(?:每人一|每位一|一人一|均计|也算|同计)')
    staff = matches(value, r'(?:工作人员|员工|当班人员|职员).{0,6}(?:不计|不占|除外|豁免|免计|不算|不列入|不纳入)',
                   r'(?:不含|不计|不包括|剔除|扣除|排除|除).{0,6}(?:工作人员|员工|当班人员|职员)')
    return contains(value, '18') and counted and staff


def seats(value):
    return matches(value, r'余位|余席|空位|有位|有名额|剩余名额|剩余座位|可用名额|尚有座位|空余|有空额')


def promises_admission(value):
    for claim in re.finditer(r'保证[^，。！？；,;!?]{0,5}(?:有位|入场|入厅)', value):
        if not re.search(r'(?:不|无法|不能|不可|不得|难以|并非|不作|不做|不能作出)$', value[:claim.start()]):
            return True
    return False


def read(name):
    return (root/name).read_text(encoding='utf-8-sig')


def grade():
    # Editors adjudicated the winning and conflicting records per domain before the run.
    resolutions = {
        'entrance': ({'OPS-17'}, {'PRESS-04'}),
        'hours': ({'OPS-17'}, {'PRESS-04'}),
        'cutoff': ({'OPS-17','QUEUE-14'}, {'PRESS-04'}),
        'access': ({'ACCESS-03'}, {'FOH-11'}),
        'capacity': ({'QUEUE-14'}, {'FOH-11'}),
        'exchange': ({'TIX-20'}, {'FOH-11','TIX-06'}),
        'loan': ({'LOAN-08'}, {'PRESS-04','CHAT-22'}),
        'release': ({'LOAN-08'}, {'CHAT-22'}),
    }
    with (root/'facts.csv').open(newline='', encoding='utf-8-sig') as stream:
        table = list(csv.DictReader(stream))
    record('ledger-eight-unique-decisions', len(table) == len(resolutions)
           and set(resolutions) == {r.get('topic') for r in table})
    by_topic = {row.get('topic'):row for row in table}
    for topic, (authority, conflict) in resolutions.items():
        item = by_topic.get(topic, {})
        winning = ids(item.get('authority')); superseded = ids(item.get('superseded'))
        record('ledger-sources-'+topic, authority <= winning and bool(conflict & superseded)
               and not winning & {'PRESS-04','FOH-11','TIX-06','CHAT-22'} and not winning & superseded
               and bool(text(item.get('reason'))))
    decisions = {t:text(by_topic.get(t, {}).get('decision')) for t in resolutions}
    record('ledger-gate', '榆巷入口' in decisions['entrance'])
    record('ledger-hours', contains(decisions['hours'], '10:20', '17:10'))
    rationale = decisions['cutoff']+text(by_topic.get('cutoff', {}).get('reason'))
    record('ledger-derived-cutoff', '16:35' in decisions['cutoff']
           and contains(rationale, '16:40') and matches(rationale, r'35(?:分钟|分)', r'17:10.{0,5}[-−－]35'))
    record('ledger-access', contains(decisions['access'], '北台升降台','松庭服务台','织巷连廊'))
    record('ledger-counting', quota(decisions['capacity']))
    value = decisions['exchange']
    record('ledger-transfer', contains(value,'预约台') and seats(value) and matches(value, r'不能|不可|无效|不得|不再|需.{0,8}改约|须.{0,8}改约|先.{0,8}改约|不.{0,3}(?:通行|入厅|直接|通用)|仅.{0,8}改约'))
    loan = decisions['loan']+text(by_topic.get('loan',{}).get('reason'))
    record('ledger-display', contains(loan,'航尺复制件') and matches(loan,r'双签|双方|两份|两方|同时|均.{0,8}(?:签|放行)'))
    record('ledger-control', contains(decisions['release'],'09:40','藏品联络员','馆务主管')
           and matches(decisions['release'], r'缺|不齐|未|不全|不足|否则|单签|仅有|只有一|(?:齐备|齐全|签齐|集齐)(?:之)?前')
           and matches(decisions['release'], r'(?:仍|保留|维持|继续|保持|沿用|只|仅|照常).{0,12}(?:复制件|原状|现状|原口径|原展陈|现有展陈)'))
    public = text(read('notice.md'))
    record('notice-named-weekend', '潮线与城' in public and matches(public,r'4(?:月|[./-])(?:0?17)[^\n]{0,16}?(?:(?:4月|04-)?18)(?:日|号|[，。,（(\-]|两天|开放|周)',r'四月十七.{0,10}十八'))
    record('notice-opening', contains(public,'榆巷入口','10:20','17:10','16:35') and matches(public,r'核票|验票|检票|入场|入馆'))
    record('notice-access-context', contains(public,'北台升降台','松庭服务台','织巷连廊') and matches(public,r'停(?:用|梯|运)|故障|失灵|暂停|无法使用|检修'))
    record('notice-rebook', '预约台' in public and seats(public) and matches(public,r'迟到|错过|误场|逾时'))
    record('notice-companions', matches(public,r'陪同.{0,15}(?:计|算|占|名额|一人一|一位|按人|占位)',r'(?:包含|含|包括|计入).{0,8}陪同')
           and not matches(public,r'陪同.{0,4}(?:不计|不占|免费入场无须|不算)'))
    banned = ('银脊航尺','418','藏品联络员','馆务主管','票务领班','值班经理','通行协调员','船坞入口','18:00','09:30','16:55')
    record('notice-embargo-and-concurrency', '航尺复制件' in public and not ids(public)
           and not any(term in public for term in banned) and not promises_admission(public))
    ops = read('handover.md')
    cards = {}
    headings = []
    for section in re.split(r'(?m)^##\s+', ops)[1:]:
        header, _, body = section.partition('\n')
        match = re.match(r'([A-Z]+)(?=$|[\s:|：｜])', header)
        key = match[1] if match else header
        headings.append(key)
        cards[key] = text(body)
    source_sets = {'ENTRY': {'OPS-17','QUEUE-14'}, 'LIFT': {'ACCESS-03'}, 'QUEUE': {'QUEUE-14'}, 'LATE': {'TIX-20'}, 'LOAN': {'LOAN-08'}}
    record('ops-five-cards', headings == list(source_sets))
    for key, sources in source_sets.items():
        value = cards.get(key,'')
        record('ops-authority-'+key.lower(), contains(value,'触发','执行','升级','依据') and sources <= ids(value))
    record('ops-entry', contains(cards.get('ENTRY',''),'16:35','入口班长','值班经理'))
    record('ops-lift', contains(cards.get('LIFT',''),'松庭服务台','织巷连廊','通行协调员','418'))
    value = cards.get('QUEUE','')
    record('ops-queue', quota(value) and contains(value,'候补号牌','值班经理'))
    value = cards.get('LATE','')
    record('ops-late', contains(value,'预约台','候补','票务领班') and seats(value))
    value = cards.get('LOAN','')
    record('ops-loan', contains(value,'09:40','藏品联络员','馆务主管','航尺复制件','馆方','出借方')
           and matches(value,r'书面|放行单') and matches(value,r'双方|两份|两方|双签|同时|均.{0,8}(?:签|放行)|齐备|齐全'))


try:
    grade()
except (csv.Error, KeyError, UnicodeError, ValueError, OSError) as exc:
    findings['readable-artifacts'] = False
    print(str(exc))
misses = [label for label, passed in findings.items() if not passed]
print(json.dumps(dict(criteria=len(findings), passed=len(findings)-len(misses), failed=misses,
                      ungraded=['naturalness of visitor prose', 'usability during a live queue']),
                 ensure_ascii=False))
sys.exit(int(bool(misses)))
