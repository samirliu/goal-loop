const {strict: assert} = require('node:assert');
const fs = require('node:fs');
const vm = require('node:vm');
const {pathToFileURL} = require('node:url');
const path = require('node:path');
const network = require('./network.js');
const mode = process.argv[2];
const tests = {
  routing: ['fast','stepfree','detour','isolated'],
  interaction: ['labels','normal-plan','disrupted-plan','keyboard'],
  mobile: ['fit','save-reload','forget','corrupt']
}[mode];
const failures = [];

function router(q) {
  const sandbox = {module:{exports:{}}, request:q, network:JSON.parse(JSON.stringify(network))};
  const old = JSON.stringify(sandbox.network);
  vm.runInNewContext(fs.readFileSync(path.join(__dirname,'router.js'),'utf8'),sandbox,{timeout:500});
  const result = vm.runInNewContext('module.exports(network,request)',sandbox,{timeout:600});
  assert.equal(JSON.stringify(sandbox.network),old,'routing changed the supplied network');
  return JSON.parse(JSON.stringify(result));
}
function checkRoute(key) {
  const q = {from:'AQ',to:'HB',stepFree:key==='stepfree',closed:[]};
  let out;
  if (key === 'fast') out = {stops:['AQ','DK','EX','HB'],edges:['e04','e05','e06'],minutes:5,transfers:0};
  if (key === 'stepfree') out = {stops:['AQ','BR','CL','EX','HB'],edges:['e01','e02','e09','e06'],minutes:10,transfers:1};
  if (key === 'detour') {
    q.closed = network.disruptions.footbridge.closed;
    out = {stops:['AQ','BR','LP','HB'],edges:['e01','e07','e08'],minutes:10,transfers:1};
  }
  if (key === 'isolated') { q.to='IS'; q.closed=['e13']; out=null; }
  assert.deepEqual(router(q),out);
}
function findPlaywright() {
  for(const key of ['playwright-core','/opt/homebrew/lib/node_modules/@playwright/cli/node_modules/playwright-core']) {
    try { return require(key); } catch {}
  }
  throw Error('local Playwright core installation required');
}
const controls = p => ({
  from:p.getByRole('combobox',{name:'From',exact:true}), to:p.getByRole('combobox',{name:'To',exact:true}),
  mask:p.getByRole('checkbox',{name:'Step-free only',exact:true}), alert:p.getByRole('combobox',{name:'Service disruption',exact:true}),
  plan:p.getByRole('button',{name:'Plan journey',exact:true}), save:p.getByRole('button',{name:'Save journey',exact:true}),
  clear:p.getByRole('button',{name:'Clear saved journey',exact:true}), status:p.getByRole('status')
});
async function routeShown(p, ids, time, changes) {
  const s=controls(p).status;
  await p.waitForFunction(t=>document.querySelector('[role=status]')?.textContent.toLowerCase().includes(t), 'min',{timeout:1200});
  const text=await s.innerText();
  assert.match(text,new RegExp('\\b'+time+'\\s*min','i')); assert.match(text,new RegExp('\\b'+changes+'\\s*transfer','i'));
  assert.deepEqual(await p.locator('#journey-stops li').evaluateAll(xs=>xs.map(x=>x.dataset.stop)),ids);
  for(const [i,id] of ids.entries()) assert((await p.locator('#journey-stops li').nth(i).innerText()).includes(network.stops[id]));
}
async function run(p, key) {
  p.setDefaultTimeout(1200);
  await p.goto(pathToFileURL(path.join(__dirname,'index.html')).href);
  const c=controls(p);
  if(key==='labels') {
    for(const k of ['from','to','mask','alert','plan','save','status']) assert(await c[k].isVisible(),k);
    assert.equal(await c.from.inputValue(),'AQ'); assert.equal(await c.to.inputValue(),'HB');
    assert.equal(await c.alert.inputValue(),'normal'); assert.equal(await c.mask.isChecked(),false); return;
  }
  if(key==='keyboard') {
    await c.plan.focus(); await p.keyboard.press('Enter');
    await routeShown(p,['AQ','DK','EX','HB'],5,0); return;
  }
  if(key==='normal-plan'||key==='fit') {
    await c.plan.click(); await routeShown(p,['AQ','DK','EX','HB'],5,0);
    if(key==='fit') {
      assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'horizontal overflow');
      const box=await c.plan.boundingBox(); assert(box.width>=44 && box.height>=44,'Plan hit target under 44 px');
    } return;
  }
  if(key==='disrupted-plan') {
    await c.to.selectOption('IS'); await c.alert.selectOption('pier');await c.plan.click();
    assert.match(await c.status.innerText(),/no route/i);
    assert.equal(await p.locator('#journey-stops li').count(),0);assert(await c.save.isDisabled());return;
  }
  if(key==='corrupt') {
    await p.evaluate(()=>localStorage.setItem('harbor.journey.v1','{invalid'));await p.reload();assert.equal(await c.from.inputValue(),'AQ');return;
  }
  await c.from.selectOption('BR');await c.mask.check();await c.plan.click();await c.save.click();await p.reload();
  assert.equal(await c.from.inputValue(),'BR');assert.equal(await c.mask.isChecked(),true);
  assert((await c.status.innerText()).includes('min'),'restored journey needs a computed status');
  if(key==='forget') {
    await c.clear.click();assert.equal(await p.evaluate(()=>localStorage.getItem('harbor.journey.v1')),null);
  }
}
(async()=>{
  let browser;
  try {
    if(mode!=='routing') browser=await findPlaywright().chromium.launch({channel:'chrome',headless:true});
    for(const key of tests) {
      let ctx;
      try {
        if(mode==='routing') checkRoute(key);
        else {
          ctx=await browser.newContext({viewport:mode==='mobile'?{width:360,height:760}:{width:1280,height:800},offline:true});
          await run(await ctx.newPage(),key);
        }
      } catch(e) { failures.push(key);console.log(key+': '+String(e.message).slice(0,850)); }
      finally { if(ctx)await ctx.close(); }
    }
  } finally { if(browser)await browser.close(); }
  console.log('GOAL_CASES all='+tests.join(',')+' failed='+(failures.join(',')||'-'));
  process.exitCode=failures.length?1:0;
})().catch(e=>{console.error(e.message);process.exit(1)});
