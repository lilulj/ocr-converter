// Temporary runtime copy keeps the user's running app and source staging untouched.
const fs=require('node:fs'),path=require('node:path'),os=require('node:os'),cp=require('node:child_process');
const root=path.resolve(__dirname,'..'),config=JSON.parse(fs.readFileSync(path.join(root,'dev.local.json'),'utf8').replace(/^\uFEFF/,''));
const interfaceCheck=process.argv.includes('--interface');
const temp=fs.mkdtempSync(path.join(os.tmpdir(),'ocr-electron-regression-'));
(async()=>{
 try{
  const bin=path.join(temp,'bin');fs.cpSync(config.electronDir||path.join(root,'desktop_dist/OCRConverterWorkbench'),bin,{recursive:true});
  const fixtures=path.join(temp,'fixtures');fs.mkdirSync(fixtures);
  const made=cp.spawnSync(config.python,['-c',`import sys;from pathlib import Path;sys.path.insert(0,sys.argv[1]);from full_regression import fixtures;fixtures(Path(sys.argv[2]))`,__dirname,fixtures],{windowsHide:true,encoding:'utf8'});
  if(made.status!==0)throw Error(made.stderr);
  const workerRoot=path.join(temp,'worker');fs.mkdirSync(workerRoot);
  fs.writeFileSync(path.join(workerRoot,'worker_cli.py'),`import sys,socket,runpy\nsys.path.insert(0,${JSON.stringify(root)})\ndef deny(*args,**kwargs): raise RuntimeError('Network blocked in UI regression')\nsocket.socket.connect=deny\nsocket.socket.connect_ex=deny\nif __name__=='__main__': runpy.run_path(${JSON.stringify(path.join(root,'worker_cli.py'))},run_name='__main__')\n`);
  const entry=path.join(bin,'resources/app');fs.writeFileSync(path.join(entry,'main.js'),`require(${JSON.stringify(path.join(__dirname,'electron_driver.cjs'))});`);
  const report=path.join(temp,'result.json');
  const env={...process.env,OCR_DEV_SOURCE:workerRoot,OCR_DEV_PYTHON:config.python,OCR_DEV_MODELS:config.models,OCR_DEV_DATA:path.join(temp,'data'),OCR_REGRESSION_SOURCE:root,OCR_REGRESSION_FIXTURE:fixtures,OCR_REGRESSION_REPORT:report};
  if(interfaceCheck){env.OCR_INTERFACE_CHECK='1';env.OCR_CAPTURE_UI_DIR=path.join(root,'交付');}
  delete env.ELECTRON_RUN_AS_NODE;
  const proc=cp.spawn(path.join(bin,'OCRConverter.exe'),[],{env,windowsHide:true,stdio:'ignore'});
  await new Promise((resolve,reject)=>{const timeout=setTimeout(()=>{cp.spawnSync('taskkill',['/PID',String(proc.pid),'/T','/F'],{windowsHide:true});reject(Error('Electron regression timeout'));},180000);proc.once('error',e=>{clearTimeout(timeout);reject(e)});proc.once('exit',code=>{clearTimeout(timeout);code===0?resolve():reject(Error('Electron exit '+code))});});
  const result=JSON.parse(fs.readFileSync(report,'utf8'));fs.writeFileSync(path.join(root,interfaceCheck?'docs/interface-results.json':'docs/electron-results.json'),JSON.stringify(result,null,2));
  console.log(JSON.stringify(result));if(result.tests.some(t=>t.status!=='passed'))process.exitCode=1;
 }catch(error){console.error(error);process.exitCode=1;}
 finally{fs.rmSync(temp,{recursive:true,force:true,maxRetries:15,retryDelay:200});}
})();
