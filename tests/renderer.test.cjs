const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const html=fs.readFileSync(path.join(__dirname,'../desktop_electron/index.html'),'utf8');
const source=fs.readFileSync(path.join(__dirname,'../desktop_electron/renderer.js'),'utf8');
class Element {
 constructor(){this.children=[];this.style={};this.dataset={};this.handlers={};this.value='';this.hidden=false;this.checked=false;this.open=false;const classes=new Set();this.classList={add:x=>classes.add(x),remove:x=>classes.delete(x),contains:x=>classes.has(x),toggle:(x,on)=>on?classes.add(x):classes.delete(x)};}
 append(...a){this.children.push(...a)}replaceChildren(){this.children=[]}setAttribute(k,v){this[k]=v}removeAttribute(k){delete this[k]}addEventListener(k,fn){this.handlers[k]=fn}querySelectorAll(){return this.children.flatMap(row=>row.children).filter(e=>e.type||e.tag==='SELECT')}
 contains(){return false}showModal(){this.open=true}close(){this.open=false}scrollIntoView(){}
}
async function harness(t,prefs={}){
 const ids=new Set([...html.matchAll(/id="([^"]+)"/g)].map(m=>m[1])),nodes=new Map();
 function $(selector){assert.ok(ids.has(selector.slice(1)),`Missing HTML element ${selector}`);if(!nodes.has(selector))nodes.set(selector,new Element());return nodes.get(selector)}
 let callback;const requests=[],controls=[];const saved={...prefs};
 const api={onEvent:fn=>callback=fn,getPrefs:async()=>saved,setPrefs:async patch=>Object.assign(saved,patch),getClosePreference:async()=>saved.closeAction||'quit',closeAction:async()=>{},windowControl:a=>controls.push(a),convert:async(...args)=>{requests.push(args);return {ok:true}},cancel:async()=>{},openOutput:async()=>true};
 const labels={classic:'经典浅色',sage:'鼠尾草绿',sand:'暖砂米色',mist:'薄雾蓝',lavender:'薰衣草紫',rose:'玫瑰粉',night:'墨蓝夜',graphite:'石墨灰',pine:'松林绿',plum:'暗梅紫'};
 const ctx=vm.createContext({document:{body:new Element(),querySelector:$,querySelectorAll:()=>[],createElement:tag=>{const e=new Element();e.tag=tag.toUpperCase();return e},addEventListener(){}},window:{ocr:api,WorkbenchTheme:{labels,normalize:v=>v in labels?v:'classic'}},localStorage:{getItem:()=>null,setItem(){}},setInterval,clearInterval,console});
 vm.runInContext(source,ctx);t.after(()=>vm.runInContext('stopElapsedTimer()',ctx));
 $('#wordLayout').value='exact';$('#imagesPaper').value='a4_portrait';$('#enhanceStyle').value='color';$('#imageDpi').value='150';
 await new Promise(r=>setImmediate(r));
 return {$,ctx,api,requests,controls,saved,event:e=>callback(e),run:code=>vm.runInContext(code,ctx)};
}
test('all ten themes render and preferences restore consistently',async t=>{
 const h=await harness(t,{theme:'night',paper:'a4_landscape',enhanceStyle:'bw',dpi:'300',wordLayout:'flow'});
 assert.equal(h.$('#themeOptions').children.length,10);assert.equal(h.$('#imagesPaper').value,'a4_landscape');assert.equal(h.$('#enhanceStyle').value,'bw');
 for(const option of h.$('#themeOptions').children)option.handlers.click();assert.equal(h.saved.theme,'plum');
});
test('paper and enhancement controls are shown only in relevant modes and submitted',async t=>{
 const h=await harness(t);h.run("setKind('searchable_pdf');setFiles(['C:/sample.png'])");assert.equal(h.$('#imagesPdfOptions').hidden,false);
 h.$('#imagesPaper').value='a4_landscape';await h.run('start()');assert.equal(h.requests[0][2].paper,'a4_landscape');h.event({type:'cancelled'});
 h.run("setKind('document_enhance')");assert.equal(h.$('#imagesPdfOptions').hidden,true);assert.equal(h.$('#enhanceOptions').hidden,false);
 h.run("setKind('searchable_pdf');setFiles(['C:/sample.pdf'])");assert.equal(h.$('#imagesPdfOptions').hidden,true);
});
test('partial insert selection explains what is missing instead of claiming ready',async t=>{
 const h=await harness(t);h.run("setKind('insert_images');setFiles(['C:/only.png'])");assert.equal(h.$('#startButton').disabled,true);assert.match(h.$('#statusText').textContent,/PDF/);
 h.run("setFiles(['C:/base.pdf'])");assert.equal(h.$('#startButton').disabled,false);
 const imageRow=h.$('#insertRows').children[1];imageRow.children.at(-1).handlers.click();assert.equal(h.$('#startButton').disabled,true);assert.match(h.$('#statusText').textContent,/图片/);
});
test('changing input options clears stale success state and old result button',async t=>{
 const h=await harness(t);h.run("setKind('images_pdf');setFiles(['C:/sample.png'])");h.event({type:'done',output:'C:/old.pdf',elapsedMs:100,result:{}});assert.equal(h.$('#openButton').hidden,false);
 h.$('#imagesPaper').value='a4_landscape';h.$('#imagesPaper').handlers.change();assert.equal(h.$('#openButton').hidden,true);assert.equal(h.$('#statusText').dataset.state,'');
});
test('cancelling restores controls and changing modes hides incompatible settings',async t=>{
 const h=await harness(t);h.run("setFiles(['C:/sample.pdf'])");await h.run('start()');assert.equal(h.$('#chooseButton').disabled,true);h.event({type:'cancelled'});assert.equal(h.$('#chooseButton').disabled,false);
 h.run("setKind('pdf_images')");assert.equal(h.$('#dpiOptions').hidden,false);assert.equal(h.$('#wordOptions').hidden,true);
});
test('default close does not ask each time; active job requires an explicit choice',async t=>{
 const h=await harness(t);await h.run('handleCloseClick(false)');assert.equal(h.controls.at(-1),'quit');assert.equal(h.$('#closeDialog').open,false);
 h.run("setFiles(['C:/sample.pdf'])");await h.run('start()');await h.run('handleCloseClick(false)');assert.equal(h.$('#closeDialog').open,true);
});
test('layout fallback is disclosed instead of claiming exact layout succeeded',async t=>{
 const h=await harness(t);h.event({type:'done',output:'C:/result.docx',elapsedMs:100,result:{needs_review:true,layout_fallback:true}});
 assert.equal(h.$('#reviewNote').hidden,false);assert.match(h.$('#reviewNote').textContent,/流式/);
});
