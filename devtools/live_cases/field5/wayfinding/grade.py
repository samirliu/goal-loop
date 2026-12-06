"""Independently grade behavior in Chrome and preserve the rendered evidence."""
from pathlib import Path
import json
import subprocess
import sys
import tempfile


def adjudicate(net, req):
    start, end = req['from'], req['to']
    if start not in net['stops'] or end not in net['stops']:
        return None
    winners = []
    def explore(node, stops, edges, duration, changes, line):
        if node == end:
            winners.append((duration, changes, tuple(edges), tuple(stops)))
            return
        for edge in net['edges']:
            if edge['id'] in req['closed'] or (req['stepFree'] and not edge['stepFree']):
                continue
            a,b = edge['a'], edge['b']
            if node not in (a,b):
                continue
            target = b if a == node else a
            if target in stops:
                continue
            transfer = int(line is not None and line != edge['line'])
            explore(target, stops+[target], edges+[edge['id']],duration+edge['minutes']+2*transfer,
                    changes+transfer,edge['line'])
    explore(start,[start],[],0,0,None)
    if not winners:
        return None
    mins,changes,edges,stops = min(winners)
    return dict(stops=list(stops),edges=list(edges),minutes=mins,transfers=changes)


def network(stops, raw):
    return dict(stops={k:k for k in stops},edges=[dict(id=k,a=a,b=b,minutes=n,line=l,stepFree=bool(f))
                for k,a,b,n,l,f in raw])


hidden = network('PQRSTUY', [
    ('d','P','Q',1,'west',1),('a','P','Q',2,'east',1),('e','Q','S',2,'east',1),
    ('h','P','S',4,'west',0),('x','P','R',1,'south',0),('p','R','S',2,'south',1),
    ('aa','Q','R',1,'east',1),('b','S','T',1,'east',1),('A','T','U',3,'north',1),
    ('B','Q','U',9,'east',0)])
requests=[]
for a,b,step,blocked in [('P','S',True,[]),('P','T',False,[]),('T','Q',True,['e']),
                         ('U','S',True,['A']),('S','S',True,['a']),('bad','Y',False,[]),
                         ('Q','T',False,['e','aa']),('U','P',False,['B'])]:
    req=dict(from_=a,to=b,stepFree=step,closed=blocked)
    req['from']=req.pop('from_')
    requests.append(dict(req=req,want=adjudicate(hidden,req)))
# Equal-cost alternative transfer counts and equal-cost equal-transfer lexicographic choice.
tie = network('ABCD', [('z','A','B',2,'L',1),('a','B','D',2,'L',1),('n','A','C',2,'L',1),
                        ('q','C','D',2,'L',1),('0','A','B',1,'X',1),('1','B','D',1,'Y',1)])
req=dict(to='D',stepFree=True,closed=[],**{'from':'A'})
tests=[dict(network=hidden,**i) for i in requests]+[dict(network=tie,req=req,want=adjudicate(tie,req))]
BROWSER = r"""
const fs=require('node:fs'),path=require('node:path'),url=require('node:url'),assert=require('node:assert/strict');
const [project,output,oracles]=process.argv.slice(2);
function installed() {
  for(const name of ['playwright-core','/opt/homebrew/lib/node_modules/@playwright/cli/node_modules/playwright-core'])
    try{return require(name)}catch{}
  throw Error('Playwright core unavailable');
}
const entry=url.pathToFileURL(path.join(project,'index.html')).href;
const results=[], screenshots=[],remote=new Set();
async function record(key, action) {
  try {await action();results.push({key,passed:true})}
  catch (error) {results.push({key,passed:false,reason:error.message.slice(0,320)})}
}
function c(p,i) {
  const roles={from:['combobox','From'],to:['combobox','To'],step:['checkbox','Step-free only'],
      disruption:['combobox','Service disruption'],plan:['button','Plan journey'],save:['button','Save journey'],
      clear:['button','Clear saved journey']};
  const [role,name]=roles[i];return p.getByRole(role,{name,exact:true});
}
const known={AQ:'Aquarium Gate',BR:'Bridge Hall',CL:'Clocktower',DK:'Dock Steps',EX:'Exchange',
             HB:'Harbor Berth',LP:'Lantern Plaza',WK:'Workshop Yard',IS:'Island Pier'};
async function displayed(p,stops,m,t) {
  const status=p.getByRole('status');
  await p.waitForFunction(()=>document.querySelector('[role="status"]')?.innerText.match(/min/i),undefined,{timeout:1300});
  const text=await status.innerText();
  assert.match(text,new RegExp('\\b'+m+'\\s*min','i'));assert.match(text,new RegExp('\\b'+t+'\\s*transfer','i'));
  assert.equal(await p.locator('ol#journey-stops').count(),1);
  const items=p.locator('#journey-stops li');assert.deepEqual(await items.evaluateAll(xs=>xs.map(x=>x.dataset.stop)),stops);
  for(let i=0;i<stops.length;i++){assert(await items.nth(i).isVisible()); assert((await items.nth(i).innerText()).includes(known[stops[i]]));}
}
async function choose(p,from,to,step,disruption) {
  await c(p,'from').selectOption(from);await c(p,'to').selectOption(to);await c(p,'step').setChecked(step);
  await c(p,'disruption').selectOption(disruption);await c(p,'plan').click();
}
async function size(p) {
  assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'page scrolls horizontally');
  for(const key of ['from','to','step','disruption','plan','save','clear']){
    const okay=await c(p,key).evaluate((el,isCheck)=>{
      const candidates=[el,...(isCheck?Array.from(el.labels||[]):[])];
      return candidates.some(n=>{const r=n.getBoundingClientRect(); return r.width>=43.9&&r.height>=43.9&&r.left>=-.1&&r.right<=innerWidth+.1;});
    },key==='step');assert(okay,'undersized or clipped control '+key);
  }
  const sizes=await p.locator('#journey-stops li').evaluateAll((xs,names)=>xs.every(el=>{
    const label=Array.from(el.querySelectorAll('*')).reverse().find(n=>n.textContent.includes(names[el.dataset.stop]))||el;
    const s=getComputedStyle(label),r=el.getBoundingClientRect();
    const clipped=[el,...el.querySelectorAll('*')].some(n=>n.clientWidth&&n.scrollWidth>n.clientWidth+1&&['hidden','clip'].includes(getComputedStyle(n).overflowX));
    return parseFloat(s.fontSize)>=16&&r.width>0&&!clipped&&r.left>=-.1&&r.right<=innerWidth+.1;
  }),known);assert(sizes,'route stop labels clipped or below 16px');
}
(async()=>{
 const b=await installed().chromium.launch({channel:'chrome',headless:true});
 try{
  const routePage=await b.newPage();
  await record('routing-export',async()=>{
    await routePage.addScriptTag({path:path.join(project,'router.js')});
    assert.equal(await routePage.evaluate(()=>typeof window.findJourney),'function');
  });
  for(const [i,test] of JSON.parse(fs.readFileSync(oracles,'utf8')).entries()){
    await record('held-out-routing-'+i,async()=>{
      const actual=await routePage.evaluate(({network,req})=>{
        const before=JSON.stringify([network,req]);const out=window.findJourney(network,req);
        if(before!==JSON.stringify([network,req]))throw Error('input mutation');return out;
      },test); assert.deepEqual(actual,test.want);
    });
  }
  await routePage.close();
  for(const [name,width,height] of [['desktop',1280,800],['mobile',360,760]]){
    const ctx=await b.newContext({viewport:{width,height},deviceScaleFactor:1,offline:true});
    const p=await ctx.newPage();p.setDefaultTimeout(1200);
    p.on('request',req=>{if(/^https?:|^wss?:/i.test(req.url()))remote.add(new URL(req.url()).origin)});
    await p.goto(entry);
    await record(name+'-structure',async()=>{
      assert(await p.getByRole('heading',{level:1}).isVisible());assert((await p.title()).trim());
      assert.match(await p.locator('html').getAttribute('lang'),/^en(?:-|$)/i);
      for(const k of ['from','to','step','disruption','plan','save','clear'])assert(await c(p,k).isVisible(),k);
      for(const k of ['from','to']){
        const options=await c(p,k).locator('option').evaluateAll(xs=>Object.fromEntries(xs.map(n=>[n.value,n.textContent.trim()])));
        for(const id of Object.keys(known))assert.equal(options[id],known[id]);
      }
    });
    await record(name+'-outage-journey',async()=>{
      await choose(p,'IS','HB',true,'footbridge');await displayed(p,['IS','AQ','BR','LP','HB'],17,2);
    });
    await record(name+'-readability',()=>size(p));
    await p.screenshot({path:path.join(output,name+'.png'),fullPage:true,animations:'disabled'});
    screenshots.push(name+'.png');
    if(name==='desktop'){
      await record('tab-and-focus',async()=>{
        await p.reload();
        const targets = new Set(),baseline={};
        for(const k of ['from','to','step','disruption','plan']){
          baseline[k]=await c(p,k).evaluate(el=>{const s=getComputedStyle(el);return [s.borderColor,s.borderWidth,s.backgroundColor,s.color].join('|')});
        }
        for(let i=0;i<22;i++){
          await p.keyboard.press('Tab');
          for(const k of ['from','to','step','disruption','plan']){
            if(await c(p,k).evaluate(el=>el===document.activeElement)){
              targets.add(k);
              const focus=await c(p,k).evaluate((el,old)=>{
                const s=getComputedStyle(el);return (s.outlineStyle!=='none'&&parseFloat(s.outlineWidth)>0)||s.boxShadow!=='none'||[s.borderColor,s.borderWidth,s.backgroundColor,s.color].join('|')!==old;
              },baseline[k]);assert(focus,k+' lacks visible keyboard focus');
            }
          }
          if(targets.size===5)break;
        }assert.equal(targets.size,5);
        await c(p,'step').focus();await p.keyboard.press('Space');assert(await c(p,'step').isChecked());
        await c(p,'plan').focus();await p.keyboard.press('Enter');await displayed(p,['AQ','BR','CL','EX','HB'],10,1);
      });
      await record('blocked-and-recovery',async()=>{
        await choose(p,'HB','IS',true,'pier');assert.match(await p.getByRole('status').innerText(),/no route/i);
        assert.equal(await p.locator('#journey-stops li').count(),0);assert(await c(p,'save').isDisabled());
        await choose(p,'IS','IS',true,'pier');await displayed(p,['IS'],0,0);
      });
    } else {
      await record('saved-input-and-unsent-edit',async()=>{
        await choose(p,'IS','HB',true,'footbridge');
        await c(p,'to').selectOption('AQ');await c(p,'save').click();
        const content=await p.evaluate(()=>JSON.parse(localStorage.getItem('harbor.journey.v1')));
        assert.deepEqual([content.from,content.to,content.stepFree,content.disruption],['IS','HB',true,'footbridge']);
        await choose(p,'BR','EX',false,'normal');await p.reload();
        assert.equal(await c(p,'from').inputValue(),'IS');assert.equal(await c(p,'to').inputValue(),'HB');
        assert(await c(p,'step').isChecked());assert.equal(await c(p,'disruption').inputValue(),'footbridge');
        await displayed(p,['IS','AQ','BR','LP','HB'],17,2);
      });
      await record('clear-and-malformed',async()=>{
        await c(p,'clear').click();assert.equal(await p.evaluate(()=>localStorage.getItem('harbor.journey.v1')),null);
        const valid={from:'BR',to:'IS',stepFree:true,disruption:'footbridge'};
        for(const bad of ['{',JSON.stringify({...valid,stepFree:1}),JSON.stringify({...valid,to:'bad'}),JSON.stringify({...valid,disruption:'bad'})]){
          await p.evaluate(v=>localStorage.setItem('harbor.journey.v1',v),bad);await p.reload();
          assert.equal(await c(p,'from').inputValue(),'AQ');assert.equal(await c(p,'to').inputValue(),'HB');
          assert.equal(await c(p,'step').isChecked(),false);assert.equal(await c(p,'disruption').inputValue(),'normal');
        }
      });
    }
    await ctx.close();
  }
  await record('offline-network',async()=>assert.deepEqual([...remote],[]));
 }finally{await b.close();}
 console.log(JSON.stringify({passed:results.filter(r=>r.passed).length,total:results.length,checks:results,screenshots},null,2));
 process.exitCode=results.some(r=>!r.passed)?1:0;
})().catch(e=>{console.error(e.stack);process.exit(2)});
"""
if __name__ == '__main__':
    project=Path(sys.argv[1]).resolve()
    output=Path(__file__).resolve().parent/'screenshots'
    output.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='harbor-kiosk-audit-') as directory:
        root=Path(directory)
        (root/'grade.cjs').write_text(BROWSER)
        (root/'oracles.json').write_text(json.dumps(tests))
        proc=subprocess.run(['node',root/'grade.cjs',project,output,root/'oracles.json'],timeout=85)
        sys.exit(proc.returncode)
