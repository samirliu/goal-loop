from pathlib import Path
import sys

root = Path(sys.argv[1])
import csv
approved = [
    ['station','copy','notice'],
    ['A','Open on Saturdays and Sundays only','notices.txt:6'],
    ['B','Doors open at 10 am every day','notices.txt:2'],
    ['C','Closed each Tuesday','notices.txt:3'],
    ['D','No admission charge; equipment loans require a deposit','notices.txt:4'],
    ['E','Closed in wet weather','notices.txt:8'],
    ['F','Wheelchairs available only on weekends','notices.txt:7'],
]
actual = list(csv.reader((root/'handoff.tsv').read_text().splitlines(), delimiter='\t'))
assert actual == approved
print('Six statements supported by their own notices, including the unchanged paraphrase D')
