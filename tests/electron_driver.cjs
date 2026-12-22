// Runs inside a temporary copy of the existing Electron runtime. No installer is generated.
const {app,BrowserWindow,dialog,clipboard,shell}=require('electron');
const fs=require('node:fs'),path=require('node:path');
const root=process.env.OCR_REGRESSION_SOURCE,fixture=process.env.OCR_REGRESSION_FIXTURE;
const records=[];let selection=[],copied='',opened='';
dialog.showOpenDialog=async()=>({canceled:false,filePaths:selection});
clipboard.writeText=text=>{copied=text};shell.showItemInFolder=p=>{opened=p};shell.openPath=async p=>{opened=p;return ''};
app.on('browser-window-created',(_event,window)=>window.hide());
require(path.join(root,'desktop_electron/main.js'));
app.whenReady().then(async()=>{
 const window=BrowserWindow.getAllWindows()[0];
 const js=code=>window.webContents.executeJavaScript(code,true);
 const wait=async predicate=>{const deadline=Date.now()+60000;while(!await predicate()){if(Date.now()>deadline)throw Error('UI timeout');await new Promise(r=>setTimeout(r,40));}};
 async function run(name,fn){const started=Date.now();try{await fn();records.push({name,status:'passed',seconds:(Date.now()-started)/1000});}catch(error){records.push({name,status:'failed',error:String(error)});}}
 try{
  if(window.webContents.isLoading())await new Promise(r=>window.webContents.once('did-finish-load',r));
  await wait(()=>js('Boolean(window.ocr)'));
  const modes=['word','excel','ppt','text','searchable_pdf','images_pdf','pdf_images','extract_pdf','insert_images','document_enhance'];
  for(const mode of modes)await run(mode,async()=>{
   const output=path.join(fixture,'ui-'+mode);fs.mkdirSync(output,{recursive:true});
   await js(`document.querySelector('[data-group="${['word','excel','ppt','text'].includes(mode)?'recognize':'pdf'}"]').click();document.querySelector('[data-kind="${mode}"]').click()`);
   selection=[output];await js("document.querySelector('#outputDirButton').click()");
   await wait(()=>js(`document.querySelector('#outputHint').textContent.includes(${JSON.stringify(output)})`));
   selection=mode==='insert_images'?[path.join(fixture,'native.pdf'),path.join(fixture,'wide.png')]:mode==='images_pdf'?[path.join(fixture,'scan.png'),path.join(fixture,'wide.png')]:[path.join(fixture,mode==='document_enhance'?'scan.png':'native.pdf')];
   await js("document.querySelector(document.querySelector('#selectedFile').hidden?'#chooseButton':'#changeButton').click()");
   await wait(()=>js("!document.querySelector('#startButton').disabled"));
   await js("document.querySelector('#startButton').click()");
   await wait(()=>js("['success','error'].includes(document.querySelector('#statusText').dataset.state)"));
   const state=await js("({state:document.querySelector('#statusText').dataset.state,text:document.querySelector('#statusText').textContent,percent:document.querySelector('#progressTrack').getAttribute('aria-valuenow'),busy:document.querySelector('#chooseButton').disabled})");
   if(state.state!=='success'||state.percent!=='100'||state.busy)throw Error(JSON.stringify(state));
   if(!fs.readdirSync(output).length)throw Error('No output');
   await js("document.querySelector('#openButton').click()");await wait(()=>Boolean(opened));
   if(mode==='text'){await js("document.querySelector('#copyButton').click()");await wait(()=>Boolean(copied));if(!copied.includes('125.50'))throw Error('Wrong copied text');}
  });
  await run('all_theme_buttons',async()=>{
   await js("document.querySelector('#themeButton').click()");
   for(const theme of ['classic','sage','sand','mist','lavender','rose','night','graphite','pine','plum']){
    await js(`document.querySelector('[data-theme="${theme}"]').click()`);
    if(!await js(`document.body.dataset.workbenchTheme===${JSON.stringify(theme)}`))throw Error(theme);
   }
   await js("document.querySelector('[data-theme=classic]').click();document.querySelector('#themeClose').click()");
  });
  if(process.env.OCR_INTERFACE_CHECK==='1')await require('./interface_checks.cjs')({window,js,wait,run,fixture,setSelection:paths=>{selection=paths}});
 }catch(error){records.push({name:'driver',status:'failed',error:String(error)});}
 finally{fs.writeFileSync(process.env.OCR_REGRESSION_REPORT,JSON.stringify({native_picker_responses_stubbed:true,actual_renderer_ipc_and_offline_worker:true,tests:records},null,2));app.quit();}
});
