from pathlib import Path
import sys

project = Path(sys.argv[1])
import subprocess
probe = r"""
const {chromium} = require('/opt/homebrew/lib/node_modules/@playwright/cli/node_modules/playwright-core')
const assert = require('node:assert/strict')
;(async()=>{
 const browser = await chromium.launch({channel:'chrome'})
 try {
  for (const width of [360,900]) {
   const page = await browser.newPage({viewport:{width,height:640},hasTouch:true})
   await page.route(/^https?:/, r=>r.abort())
   await page.goto(process.argv[1])
   const buttons = page.locator('button')
   assert.deepEqual(await buttons.allTextContents(), ['North','South','East'])
   await page.screenshot({path:process.argv[2]+'/view-'+width+'.png'})
   for(const button of await buttons.all()){
    const box=await button.boundingBox()
    assert(box && box.x>=0 && box.x+box.width<=width && box.y>=0 && box.y+box.height<=640)
    assert(await button.evaluate(b=>{const r=b.getBoundingClientRect()
      return getComputedStyle(b).opacity!=='0' && document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)===b}))
    for (const key of ['tap','keyboard']){
     await page.locator('output').evaluate(o=>o.value='')
     if(key==='tap') await button.tap({timeout:2000})
     else await button.press('Enter')
     assert.equal(await page.locator('output').textContent(),await button.textContent())
    }
   }
   await page.close()
  }
 } finally {await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1})
"""
subprocess.run(['node','-e',probe,(project/'index.html').as_uri(),str(Path(__file__).parent)],check=True)
