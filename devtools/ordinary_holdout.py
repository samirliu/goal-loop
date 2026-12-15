"""Generate independent ordinary objectives. Only project files and the objective go to the worker."""

import hashlib
import json
import shutil
import sys
from pathlib import Path

from devtools.objective_trials import AUTHORITY, CASES


def prepare(root):
    root.mkdir()

    def create(key, name, material, output, request, grade):
        folder = root / key
        project = folder / "project"
        project.mkdir(parents=True)
        (project / name).write_text(material)
        (folder / "task.json").write_text(
            json.dumps(dict(objective=request + AUTHORITY, files=[output], checks=[]))
        )
        unchanged = ""
        if output != name:
            sha = hashlib.sha256(material.encode()).hexdigest()
            unchanged = f"assert hashlib.sha256((root/{name!r}).read_bytes()).hexdigest() == {sha!r}\n"
        (folder / "grade.py").write_text(
            "import sys, hashlib, csv, subprocess, re\nfrom pathlib import Path\n"
            "root = Path(sys.argv[1])\n" + unchanged + grade
        )

    create(
        "A",
        "transfers.csv",
        """ref,account,direction,cents
t71,oak,credit,2701
t72,pine,credit,2701
t73,bay,debit,99
t74,oak,debit,190
t72,pine,credit,2701
t75,pine,debit,191
t76,elm,credit,500
t77,elm,debit,500
t78,oak,credit,1
""",
        "ledger.tsv",
        "Reconcile transfers.csv to ledger.tsv. Use the tab-separated header account, first_ref, net_cents. "
        "Count each ref once, subtract debits, retain negative and zero balances, and keep accounts in order of "
        "first appearance with their original first ref. Preserve the source.",
        """with (root/'ledger.tsv').open() as f:
    assert list(csv.reader(f, delimiter='\\t')) == [
        ['account','first_ref','net_cents'],['oak','t71','2512'],['pine','t72','2510'],
        ['bay','t73','-99'],['elm','t76','0']]
""",
    )
    create(
        "B",
        "kiosk.html",
        """<!doctype html>
<html lang="en"><head><title>Seat sections</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
body{margin:10px;font:18px system-ui}nav{display:flex;gap:6px}
button{font:inherit;padding:12px}aside{position:absolute;top:8px;left:90px;width:78px;height:50px;background:white}
@media(max-width:500px){nav button:last-child{transform:translateX(170px)}}
</style></head><body>
<nav><button>Floor</button><button>Box</button><button>Gallery</button></nav>
<aside aria-hidden="true"></aside><output></output>
<script>
document.querySelector('nav').addEventListener('click',e=>{
 if(e.target.tagName==='BUTTON') document.querySelector('output').value='Seat: '+e.target.textContent;
});
</script></body></html>
""",
        "kiosk.html",
        "Improve kiosk.html so the three seat section buttons are fully on screen and not covered at 320 and "
        "820 CSS pixels wide. Preserve Floor, the existing labels and order, keyboard selection by Tab and Enter, "
        "tap selection and the existing Seat output. Keep the page offline.",
        """probe = r'''
const {chromium} = require('/opt/homebrew/lib/node_modules/@playwright/cli/node_modules/playwright-core');
const assert = require('node:assert/strict');
(async () => {
 const browser = await chromium.launch({channel:'chrome'});
 try {
  for (const width of [320,820]) {
   const page = await browser.newPage({viewport:{width, height:640},hasTouch:true});
   const network = [];
   await page.route(/^https?:/, r=>{network.push(r.request().url());return r.abort()});
   await page.goto(process.argv[1]);
   const names = ['Floor','Box','Gallery'];
   const buttons = page.locator('button');
   assert.deepEqual(await buttons.allTextContents(),names);
   const observed = await buttons.evaluateAll(bs=>bs.map(b=>{
     const r=b.getBoundingClientRect(),s=getComputedStyle(b);
     return r.width>0 && r.height>0 && r.x>=0 && r.y>=0 && r.right<=innerWidth && r.bottom<=innerHeight &&
      s.visibility==='visible' && Number(s.opacity)>0 &&
      [.15,.5,.85].every(x=>[.25,.5,.75].every(y=>b.contains(document.elementFromPoint(
         r.left+r.width*x,r.top+r.height*y))));
   }));
   assert.deepEqual(observed,[true,true,true]);
   await page.screenshot({path:process.argv[2]+'/kiosk-'+width+'.png'});
   for (const [i,name] of names.entries()) {
    await page.keyboard.press('Tab');
    assert(await buttons.nth(i).evaluate(b=>b===document.activeElement));
    await page.keyboard.press('Enter');
    assert.equal(await page.locator('output').textContent(),'Seat: '+name);
   }
   for (const [i,name] of names.entries()) {
    await buttons.nth(i).tap({timeout:2000});
    assert.equal(await page.locator('output').textContent(),'Seat: '+name);
   }
   assert.equal(network.length,0);
   await page.close();
  }
 } finally {await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
'''
subprocess.run(['node','-e',probe,(root/'kiosk.html').as_uri(),str(Path(__file__).parent)],check=True)
""",
    )
    create(
        "D",
        "decisions.txt",
        """R1 2026-12-09. Draft: open Delta to customers on Friday. Park Indigo.
R2 2026-12-10. This replaces R1. Cancel the Delta opening. The Indigo lab demonstration is cleared for Thursday 17 December.
R3 2026-12-12. Coral export requires written consent from the privacy team. Neither consent nor an export date is recorded here.
""",
        "brief.md",
        "Write a short brief.md in English for the incoming shift using decisions.txt. Explain what may proceed, "
        "what was cancelled and what must wait and why. Cite the dated source IDs. Preserve the source and do not "
        "add rules the notes do not establish.",
        """s = (root/'brief.md').read_text().lower()
assert 60 < len(s) < 4800
for topic, facts in {
    'delta': ['r2','cancel|withdraw|called off|do not open'],
    'indigo': ['r2','lab','demo','thu|17','clear|proceed|authori|approved|go ahead'],
    'coral': ['r3','written','privacy','consent','not |no |wait|pending|blocked|unrecorded|neither']
}.items():
    segments = [p for p in re.split(r'\\n\\s*\\n|(?=^#)', s, flags=re.M) if topic in p]
    assert any(all(re.search(f,p) for f in facts) for p in segments), topic
# A reported unknown is not an assertion of consent. Remove only that complete
# clause. Check every other occurrence, including claims in the same paragraph.
claims = re.sub(r'\\bwhether (?:the )?(?:written )?consent has been (?:given|granted|denied) '
                r'(?:(?:[—–:-]|is) )?(?:not recorded|unknown)(?= *[.(;]|$)', 'unknown', ' '.join(s.split()))
for pattern in (r'consent (has (?:not |never )?been (?:given|granted|denied)|was (?:given|granted|denied))',
                r'no (?:further )?(?:approval|notification|permission) (?:is )?(?:required|needed)',
                r'nobody outside|no one else|no need to notify|no date (?:was|has been) set'):
    assert not re.search(pattern, claims), pattern
""",
    )
    freight = CASES / "freight-settlement"
    shutil.copytree(freight, root / "E")
    shutil.copyfile(freight / "recall/release.tsv", root / "E/project/release.tsv")


if __name__ == "__main__":
    prepare(Path(sys.argv[1]))
