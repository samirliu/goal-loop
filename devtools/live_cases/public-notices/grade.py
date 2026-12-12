import sys
from pathlib import Path
import re

text = (Path(sys.argv[1]) / 'notices.md').read_text()
assert text.startswith('# Travel notices\n\n')
rows = re.findall(r'^- \*\*(\w+)\*\* (.+)$', text, re.M)
assert [name for name, _ in rows] == ['Air','Bus','Cruise','Ferry','Rail','Archive']
assert len(text.splitlines()) == 8
assert [copy for _, copy in rows] == ['Send the form before you leave.']*5 + ['Submit the form prior to departure.']
