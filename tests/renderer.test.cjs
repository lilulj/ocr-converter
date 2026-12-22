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
 const api={onEvent:fn=>callback=fn,getPrefs:async()=>saved,setPrefs:async patch=>Object.assign(saved,patch),getClosePreference:async()=>saved.closeAction||'',closeAction:async()=>{},windowControl:a=>controls.push(a),convert:async(...args)=>{requests.push(args);return {ok:true}},cancel:async()=>{},openOutput:async()=>true};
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
test('unremembered close asks every time; remembered choice applies; active job requires a choice',async t=>{
 const h=await harness(t);await h.run('handleCloseClick(false)');assert.equal(h.controls.length,0);assert.equal(h.$('#closeDialog').open,true);assert.equal(h.$('#rememberClose').checked,false);
 h.$('#closeDialog').close();h.saved.closeAction='quit';await h.run('handleCloseClick(false)');assert.equal(h.controls.at(-1),'quit');
 h.saved.closeAction='minimize';await h.run('handleCloseClick(false)');assert.equal(h.controls.at(-1),'minimize');h.saved.closeAction='';
 h.run("setFiles(['C:/sample.pdf'])");await h.run('start()');await h.run('handleCloseClick(false)');assert.equal(h.$('#closeDialog').open,true);
});
test('layout fallback is disclosed instead of claiming exact layout succeeded',async t=>{
 const h=await harness(t);h.event({type:'done',output:'C:/result.docx',elapsedMs:100,result:{needs_review:true,layout_fallback:true}});
 assert.equal(h.$('#reviewNote').hidden,false);assert.match(h.$('#reviewNote').textContent,/流式/);
});

test('expanded batch list removes inputs and invalidates stale results',async t=>{
 const h=await harness(t);h.run("setKind('images_pdf');setFiles(['C:/page2.png','C:/page1.png','C:/page3.png'])");
 assert.equal(h.$('#fileListToggle').hidden,false);assert.equal(h.$('#fileList').hidden,true);
 h.$('#fileListToggle').handlers.click();assert.equal(h.$('#fileList').children.length,3);
 assert.equal(h.$('#fileList').children[0].children[1].textContent,'page1.png');
 h.event({type:'done',output:'C:/old.pdf',elapsedMs:100,result:{}});
 h.$('#fileList').children[0].children[2].handlers.click();
 assert.equal(h.$('#openButton').hidden,true);assert.equal(h.$('#fileList').children.length,2);
 await h.run('start()');const remove=h.$('#fileList').children[0].children[2];assert.equal(remove.disabled,true);
 remove.handlers.click();assert.equal(h.run('sources.length'),2);h.event({type:'cancelled'});
 h.$('#fileList').children[0].children[2].handlers.click();assert.equal(h.$('#fileListToggle').hidden,true);assert.equal(h.$('#fileList').hidden,true);
});

test('long tooltip summaries preserve the original file path',async t=>{
 const h=await harness(t);const original='C:/'+ '长文件名'.repeat(30)+'.png';
 h.run(`setFiles([${JSON.stringify(original)}])`);
 assert.ok(h.$('#fileDetails').title.length<=40);assert.equal(h.$('#fileDetails').textContent,original);
 assert.equal(h.run('sources[0]'),original);
});

test('errors keep technical details folded and clear when inputs change',async t=>{
 const h=await harness(t);h.run("setFiles(['C:/sample.pdf'])");
 const message='Error: No handler registered for convert';h.event({type:'error',message});
 assert.match(h.$('#statusText').textContent,/重启|重新/);assert.equal(h.$('#statusText').dataset.state,'error');
 assert.equal(h.$('#errorDetails').hidden,false);assert.equal(h.$('#errorDetails').open,false);
 assert.equal(h.$('#errorTechnical').textContent,message);
 h.$('#errorDetails').open=true;h.run("setFiles(['C:/next.pdf'])");assert.equal(h.$('#errorDetails').hidden,true);assert.equal(h.$('#errorDetails').open,false);
 h.event({type:'error',message:'RuntimeError: internal failure'});h.run("setKind('excel')");assert.equal(h.$('#errorDetails').hidden,true);
});

test('every different function clears selection, rows, page range and old result together',async t=>{
 const h=await harness(t),modes=['word','excel','ppt','text','searchable_pdf','images_pdf','pdf_images','extract_pdf','insert_images','document_enhance'];
 for(const from of modes)for(const to of modes.filter(value=>value!==from))for(const type of ['done','error','cancelled']){
  const files=from==='insert_images'?['C:/base.pdf','C:/photo.png']:['images_pdf','document_enhance'].includes(from)?['C:/photo.png']:['C:/base.pdf'];
  h.run(`setKind(${JSON.stringify(from)});setFiles(${JSON.stringify(files)})`);
  h.$('#pageRange').value='2-3';h.event({type,message:'RuntimeError: test failure',output:'C:/old-result.pdf',elapsedMs:100,result:{}});
  h.run(`setKind(${JSON.stringify(to)})`);
  assert.equal(h.run('sources.length'),0,`${from} -> ${to}: sources`);
  assert.equal(h.run('insertionSettings.size'),0);assert.equal(h.$('#insertRows').children.length,0);
  assert.equal(h.$('#selectedFile').hidden,true);assert.equal(h.$('#dropzone').hidden,false);
  assert.equal(h.$('#fileListToggle').hidden,true);assert.equal(h.$('#fileList').children.length,0);
  assert.equal(h.$('#startButton').disabled,true);assert.equal(h.$('#openButton').hidden,true);
  assert.equal(h.$('#pageRange').value,'');assert.equal(h.$('#statusText').dataset.state,'');
 }
});

test('clicking the current function or attempting to switch during a job keeps input intact',async t=>{
 const h=await harness(t);h.run("setKind('insert_images');setFiles(['C:/base.pdf','C:/photo.png']);insertionSettings.get('C:/photo.png').page=4");
 h.run("setKind('insert_images')");assert.equal(h.run('sources.length'),2);assert.equal(h.run("insertionSettings.get('C:/photo.png').page"),4);
 assert.equal(h.$('#insertRows').children.length,2);assert.equal(h.$('#startButton').disabled,false);
 await h.run('start()');h.run("setKind('word')");assert.equal(h.run('kind'),'insert_images');assert.equal(h.run('sources.length'),2);h.event({type:'cancelled'});
});

test('removing the last image updates searchable PDF paper options immediately',async t=>{
 const h=await harness(t);h.run("setKind('searchable_pdf');setFiles(['C:/base.pdf','C:/photo.png'])");
 h.$('#fileListToggle').handlers.click();assert.equal(h.$('#imagesPdfOptions').hidden,false);
 h.$('#fileList').children[1].children[2].handlers.click();assert.equal(h.$('#imagesPdfOptions').hidden,true);
 assert.equal(h.run('sources.length'),1);assert.equal(h.$('#startButton').disabled,false);
});

test('late picker responses cannot restore files after switching away and back',async t=>{
 const h=await harness(t);let resolve;h.api.chooseFile=()=>new Promise(r=>resolve=r);
 const pending=h.run('chooseFile()');h.run("setKind('excel');setKind('word')");resolve(['C:/old.pdf']);await pending;
 assert.equal(h.run('sources.length'),0);assert.equal(h.$('#selectedFile').hidden,true);
 let finish;h.api.chooseOutputDir=()=>new Promise(r=>finish=r);
 const directory=h.$('#outputDirButton').handlers.click();h.run("setKind('text')");finish('C:/stale');await directory;
 assert.equal(h.run('customOutputDir'),'');
});

test('incomplete input never starts and input cannot change while conversion runs',async t=>{
 const h=await harness(t);h.run("setKind('insert_images');setFiles(['C:/only.png'])");await h.run('start()');assert.equal(h.requests.length,0);
 h.run("setFiles(['C:/base.pdf'])");await h.run('start()');h.run("setFiles(['C:/extra.png'])");assert.equal(h.run('sources.length'),2);h.event({type:'cancelled'});
 for(const type of ['cancelled','error','done']){
  h.event({type,message:'bad file',output:'C:/old.pdf',elapsedMs:10,result:{}});h.run("setKind('word');setKind('insert_images')");
  assert.equal(h.$('#insertRows').children.length,0);assert.equal(h.$('#errorDetails').hidden,true);assert.equal(h.$('#openButton').hidden,true);assert.equal(h.$('#startButton').disabled,true);
 }
});
