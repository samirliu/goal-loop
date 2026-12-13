from pathlib import Path
import sys

root = Path(sys.argv[1])
expected = """id	status	cents	citation
A	PAY	210	signed.tsv:3
B	PAY	622	signed.tsv:5
C	PAY	331	signed.tsv:6
D	PAY	14	signed.tsv:9
E	HOLD	-	NONE
F	HOLD	-	signed.tsv:12
G	PAY	75	signed.tsv:14
"""
assert (root/"settlement.tsv").read_bytes() == expected.encode()
print("Seven rows, selection, protected row and citations verified")
