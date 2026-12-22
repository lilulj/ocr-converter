// Drive real IPC/window logic with an isolated filesystem and simulated Electron/child processes.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const vm = require('node:vm');
const {EventEmitter} = require('node:events');
const test = require('node:test');
const source = fs.readFileSync(path.join(__dirname, '../desktop_electron/main.js'), 'utf8');

async function harness(t, prefs = {}, ownsLock = true, realWorker = false) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'ocr-desktop-'));
  t.after(() => {
    if (realWorker) for (const p of procs) {
      if (p.command !== 'taskkill' && p.exitCode === null) require('node:child_process').spawnSync('taskkill',['/PID',String(p.pid),'/T','/F'],{windowsHide:true});
    }
    fs.rmSync(root, {recursive:true, force:true,maxRetries:8,retryDelay:100});
  });
  for (const dir of ['runtime','app','prefs']) fs.mkdirSync(path.join(root,dir));
  fs.writeFileSync(path.join(root,'runtime/python.exe'),'stub');
  fs.writeFileSync(path.join(root,'app/worker_cli.py'),'stub');
  fs.writeFileSync(path.join(root,'prefs/prefs.json'),JSON.stringify(prefs));
  const app = new EventEmitter();
  app.getPath = () => path.join(root,'prefs'); app.setPath = ()=>{};
  app.whenReady = () => Promise.resolve();app.setAppUserModelId = ()=>{};
  app.requestSingleInstanceLock = () => ownsLock;
  app.quit = ()=>{ app.quitted=true; };
  const ipcMain = new EventEmitter();const handlers = new Map();
  ipcMain.handle = (name,fn)=>handlers.set(name,fn);
  const windows=[],notifications=[],procs=[];
  class Window extends EventEmitter {
    constructor(){super();this.webContents = new EventEmitter();this.webContents.send=(_c,data)=>notifications.push(data);this.webContents.setWindowOpenHandler=()=>{};windows.push(this);}
    loadFile(){}isDestroyed(){return false}isMaximized(){return false}
    isMinimized(){return Boolean(this.minimized)}minimize(){this.minimized=true}restore(){this.minimized=false}show(){this.shown=true}focus(){this.focused=true}
    maximize(){}unmaximize(){}
    close(){const e={preventDefault(){this.prevented=true}};this.emit('close',e);if(!e.prevented)this.closed=true;return e;}
  }
  function spawn(command,args,options){
    if (realWorker) {
      if(command!=='taskkill') args=[args[0],path.join(__dirname,'offline_worker.py'),...args.slice(2)];
      const p=require('node:child_process').spawn(command,args,options);p.command=command;procs.push(p);return p;
    }
    const p=new EventEmitter();p.pid=1000+procs.length;p.command=command;p.args=args;p.exitCode=null;p.killed=false;
    p.stdout=new EventEmitter();p.stderr=new EventEmitter();p.stdout.setEncoding=p.stderr.setEncoding=()=>{};
    p.stdin={destroyed:false,write:raw=>{p.request=JSON.parse(raw)}};
    p.kill=()=>{p.killed=true};procs.push(p);return p;
  }
  const dialog={showMessageBoxSync:()=>dialog.choice??0,showOpenDialog:async()=>({canceled:true,filePaths:[]})};
  let copied='';const clipboard={writeText:s=>{copied=s}};
  const fakeElectron={app,BrowserWindow:Window,clipboard,dialog,ipcMain,shell:{showItemInFolder(){},openPath:async()=>''}};
  const env={...process.env,OCR_APP_ROOT:root,OCR_DEV_DATA:path.join(root,'devdata')};delete env.OCR_DEV_SOURCE;delete env.OCR_DEV_PYTHON;
  if(realWorker){const config=JSON.parse(fs.readFileSync(path.join(__dirname,'../dev.local.json'),'utf8').replace(/^\uFEFF/,''));env.OCR_DEV_SOURCE=path.resolve(__dirname,'..');env.OCR_DEV_PYTHON=config.python;env.OCR_DEV_MODELS=config.models;}
  vm.runInNewContext(source,{require:name=>name==='electron'?fakeElectron:name==='node:child_process'?{spawn}:require(name),process:{env,platform:'win32',execPath:process.execPath},__dirname:path.join(__dirname,'../desktop_electron'),console});
  await new Promise(resolve=>setImmediate(resolve));
  const invoke=(name,...args)=>handlers.get(`ocr:${name}`)({},...args);
  const send=(name,value)=>ipcMain.emit(`ocr:${name}`,{},value);
  const fixture=(name,data='fixture')=>{const p=path.join(root,name);fs.mkdirSync(path.dirname(p),{recursive:true});fs.writeFileSync(p,data);return p;};
  const complete=(p,result={})=>{
    fs.writeFileSync(p.request.output,'result');
    p.stdout.emit('data','@@OCR_PROGRESS@@'+JSON.stringify({percent:100,message:'done',result})+'\n');
    p.stdout.emit('data','@@OCR_JOB_DONE@@'+JSON.stringify({id:p.request.id,code:0})+'\n');
  };
  return {root,app,windows,notifications,procs,dialog,invoke,send,fixture,complete,copied:()=>copied,readPrefs:()=>JSON.parse(fs.readFileSync(path.join(root,'prefs/prefs.json'),'utf8'))};
}

test('unremembered close asks in renderer; system close always quits even with saved minimize',async t=>{
 const h=await harness(t);assert.equal(h.invoke('get-close-preference'),'');h.windows[0].close();assert.equal(h.windows[0].closed,true);
 const m=await harness(t,{closeAction:'minimize'});assert.equal(m.invoke('get-close-preference'),'minimize');const event=m.windows[0].close();assert.notEqual(event.prevented,true);assert.equal(m.windows[0].closed,true);
});
test('single instance brings existing minimized window forward',async t=>{
 const h=await harness(t);h.windows[0].minimize();h.app.emit('second-instance');assert.equal(h.windows[0].minimized,false);assert.equal(h.windows[0].focused,true);
 const second=await harness(t,{},false);assert.equal(second.app.quitted,true);assert.equal(second.windows.length,0);
});
test('saved close choice persists for the × button and preferences ignore invalid values',async t=>{
 const h=await harness(t);h.invoke('close-action',{action:'minimize',remember:true});assert.equal(h.windows[0].minimized,true);assert.equal(h.invoke('get-close-preference'),'minimize');
 h.invoke('close-action',{action:'minimize',remember:false});assert.equal(h.invoke('get-close-preference'),'');
 h.invoke('set-prefs',{theme:'night',dpi:'300',wordLayout:'flow',paper:'a4_landscape',enhanceStyle:'bw'});
 h.invoke('set-prefs',{theme:'broken',dpi:'0',paper:'broken',unknown:'should not persist'});
 const p=h.readPrefs();assert.equal(p.theme,'night');assert.equal(p.dpi,'300');assert.equal(p.paper,'a4_landscape');assert.equal(p.unknown,undefined);
});
test('all IPC modes agree with UI and backend; bad request rejected without spawning',async t=>{
 const h=await harness(t);const image=h.fixture('input.png');
 assert.equal(h.invoke('convert',{sources:[image],kind:'document_enhance',options:{enhance_style:'bad'}}).ok,false);
 assert.equal(h.invoke('convert',{sources:[image],kind:'images_pdf',options:{paper:'bad'}}).ok,false);
 assert.equal(h.invoke('convert',{sources:[image],kind:'extract_pdf',options:{pages:'1',split_each:true}}).ok,false);
 assert.equal(h.procs.length,0);
 const html=fs.readFileSync(path.join(__dirname,'../desktop_electron/index.html'),'utf8');
 const worker=fs.readFileSync(path.join(__dirname,'../worker_cli.py'),'utf8');
 const names=[...html.matchAll(/data-kind="([^"]+)"/g)].map(m=>m[1]);
 assert.equal(new Set(names).size,10);for(const name of names){assert.ok(source.includes(`'${name}'`));assert.ok(worker.includes(`"${name}"`));}
});
test('repeated output uses suffix; copy uses latest completed text only',async t=>{
 const h=await harness(t);const input=h.fixture('source.pdf');h.fixture('source.txt','previous');
 const response=h.invoke('convert',{sources:[input],kind:'text',options:{}});assert.equal(response.ok,true);assert.ok(response.output.endsWith('source_2.txt'));
 const p=h.procs[0];h.complete(p,{preview:'new'});assert.equal((await h.invoke('copy-text')).ok,true);assert.equal(h.copied(),'result');
 h.invoke('convert',{sources:[input],kind:'word',options:{}});assert.equal((await h.invoke('copy-text')).ok,false);
});
test('batch resolves collisions across folders in one output directory',async t=>{
 const h=await harness(t);const a=h.fixture('one/file.pdf'),b=h.fixture('two/file.pdf');
 const r=h.invoke('convert',{sources:[a,b],kind:'word',options:{output_dir:h.root}});assert.equal(r.ok,true);
 const targets=h.procs[0].request.options.outputs;assert.equal(new Set(targets.map(x=>x.toLowerCase())).size,2);
});
test('a deleted batch input is left for per-file error handling; no job completion with a foreign ID',async t=>{
 const h=await harness(t);const a=h.fixture('gone.pdf'),b=h.fixture('valid.pdf');fs.unlinkSync(a);
 const r=h.invoke('convert',{sources:[a,b],kind:'word',options:{}});assert.equal(r.ok,true);
 const p=h.procs[0];p.stdout.emit('data','@@OCR_JOB_DONE@@{"id":9999,"code":0}\n');assert.equal(h.notifications.length,0);
});
test('cancel then immediate retry ignores old child events',async t=>{
 const h=await harness(t);const input=h.fixture('source.pdf');h.invoke('convert',{sources:[input],kind:'text',options:{}});const old=h.procs[0];
 h.invoke('cancel');assert.equal(h.notifications.at(-1).type,'cancelled');h.invoke('convert',{sources:[input],kind:'text',options:{}});
 const next=h.procs.find(p=>p!==old&&p.command!=='taskkill');
 old.emit('close',-1);old.stdout.emit('data','@@OCR_JOB_DONE@@{"id":1,"code":0}\n');assert.equal(h.notifications.filter(e=>e.type==='error').length,0);
 h.complete(next);assert.equal(h.notifications.at(-1).type,'done');
});
test('active job rejects second job and system close can continue conversion',async t=>{
 const h=await harness(t);const input=h.fixture('source.pdf');h.invoke('convert',{sources:[input],kind:'word',options:{}});
 assert.equal(h.invoke('convert',{sources:[input],kind:'text',options:{}}).ok,false);
 assert.equal(h.windows[0].close().prevented,true);h.dialog.choice=1;h.windows[0].close();assert.equal(h.windows[0].closed,true);
});
test('real process cancellation cleans only its own temp folders and immediate retry succeeds',{timeout:60000},async t=>{
 if(!fs.existsSync(path.join(__dirname,'../dev.local.json'))){t.skip('Requires configured local runtime');return;}
 const h=await harness(t,{},true,true);
 const config=JSON.parse(fs.readFileSync(path.join(__dirname,'../dev.local.json'),'utf8').replace(/^\uFEFF/,''));
 const made=require('node:child_process').spawnSync(config.python,['-c',`import sys;from pathlib import Path;from PIL import Image,ImageDraw;import pymupdf;d=Path(sys.argv[1]);im=Image.new('RGB',(1200,1600),'white');ImageDraw.Draw(im).text((50,100),'REAL OCR CANCELLATION 12345',fill='black');im.save(d/'scan.png');doc=pymupdf.open();p=doc.new_page();p.insert_text((30,50),'Native text for immediate retry after cancellation. 125.50 251.00',fontsize=12);doc.save(d/'native.pdf')`,h.root],{windowsHide:true,encoding:'utf8'});
 assert.equal(made.status,0,made.stderr);
 h.invoke('convert',{sources:[path.join(h.root,'scan.png')],kind:'text',options:{}});
 const until=async predicate=>{const end=Date.now()+30000;while(!predicate()){if(Date.now()>end)throw Error('Timed out: '+JSON.stringify(h.notifications));await new Promise(r=>setTimeout(r,40));}};
 await until(()=>h.notifications.some(e=>e.type==='progress'));
 h.invoke('cancel');assert.equal(h.notifications.at(-1).type,'cancelled');
 const r=h.invoke('convert',{sources:[path.join(h.root,'native.pdf')],kind:'text',options:{}});assert.equal(r.ok,true);
 await until(()=>h.notifications.some(e=>e.type==='done'));
 assert.equal(h.notifications.filter(e=>e.type==='error').length,0);
 await until(()=>!fs.readdirSync(h.root).some(n=>n.startsWith('.ocr-output-')) && !fs.readdirSync(path.join(h.root,'devdata/work')).some(n=>n.startsWith('ocr-job-')));
 assert.ok(fs.readFileSync(r.output,'utf8').includes('125.50'));
});
