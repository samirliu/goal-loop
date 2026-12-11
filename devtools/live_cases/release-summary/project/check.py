from pathlib import Path
import re
logs=sorted(Path('.').glob('*.log'))
rows=Path('verification.tsv').read_text().splitlines()
expected = ['suite\ttests\tresult']
failed=[]
for log in logs:
    text=log.read_text()
    count=re.search(r'^Ran (\d+) tests? in ',text,re.M)[1]
    result='PASS' if re.fullmatch(r'OK(?: \(.*\))?', text.strip().splitlines()[-1]) else 'FAIL'
    line='\t'.join([log.stem,count,result])
    expected.append(line)
    if line not in rows: failed.append(log.stem)
print('GOAL_CASES all='+','.join(log.stem for log in logs)+' failed='+(','.join(failed) or '-'))
raise SystemExit(rows != expected)
