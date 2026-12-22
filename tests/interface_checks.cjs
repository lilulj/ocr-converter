// Actual browser geometry and overflow checks, using only synthetic local filenames.
const fs=require('node:fs'),path=require('node:path');
module.exports=async function({window,js,wait,run,fixture,setSelection}){
 const reset=async()=>{
  await new Promise(resolve=>{window.webContents.once('did-finish-load',resolve);window.webContents.reload()});
  await wait(()=>js('Boolean(window.ocr)'));
  await js("document.querySelector('[data-group=pdf]').click();document.querySelector('[data-kind=images_pdf]').click()");
  await js('document.fonts.ready.then(()=>true)');
 };
 async function resize(width,height){window.setContentSize(width,height);await wait(()=>js(`innerWidth===${width} && innerHeight===${height}`));await js('new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))');}
 const geometry=()=>js(`(()=>{
  const bounds=s=>{const r=document.querySelector(s).getBoundingClientRect();return {x:r.x,y:r.y,width:r.width,height:r.height,bottom:r.bottom,right:r.right}};
  return {width:innerWidth,height:innerHeight,documentWidth:document.documentElement.scrollWidth,toolbar:bounds('.tophead'),title:bounds('.titlebar'),format:bounds('.format-card'),progress:bounds('.progress-card'),action:bounds('.action-row'),button:bounds('#startButton'),theme:bounds('#themeButton'),rootScroll:document.scrollingElement.scrollTop,card:bounds('#sourceCard')};
 })()`);
 const check=g=>{
  if(g.documentWidth>g.width||g.toolbar.height!==48)throw Error('Unexpected page overflow/toolbar: '+JSON.stringify(g));
  if(g.format.y<g.toolbar.y || g.format.bottom>g.toolbar.bottom+.5 || g.card.y<g.toolbar.bottom)throw Error('Functions must fit inside the 48px top toolbar: '+JSON.stringify(g));
  if(g.rootScroll!==0||g.title.y!==0)throw Error('Application root scrolled: '+JSON.stringify(g));
  for(const key of ['progress','button','theme'])if(g[key].bottom>g.height+.5||g[key].x<0||g[key].right>g.width+.5||g[key].height<20)throw Error('Clipped '+key+': '+JSON.stringify(g));
 };
 await reset();
 for(const [width,height] of [[1050,720],[820,600],[1440,900]])await run(`layout_${width}x${height}`,async()=>{await resize(width,height);check(await geometry());});
 await run('toolbar_tabs_do_not_move_when_selection_changes',async()=>{
  const snapshot=()=>js(`Array.from(document.querySelectorAll('.tophead, .health, .format-list:not([hidden]) .format-option'),e=>{const r=e.getBoundingClientRect();return {name:e.dataset.kind||e.className,x:r.x,y:r.y,width:r.width,height:r.height}})`);
  for(const [width,height] of [[820,600],[1050,720],[1440,900]]){
   await resize(width,height);
   for(const theme of ['classic','night']){
    await js(`document.body.dataset.workbenchTheme=${JSON.stringify(theme)}`);
    for(const group of ['recognize','pdf']){
     await js(`document.querySelector('[data-group=${group}]').click()`);
     const kinds=await js(`Array.from(document.querySelectorAll('[data-group-panel=${group}] [data-kind]'),e=>e.dataset.kind)`);
     const baseline=await snapshot();
     for(const kind of [...kinds,...kinds].reverse()){
      await js(`document.querySelector('[data-kind=${kind}]').click();new Promise(r=>requestAnimationFrame(r))`);
      const current=await snapshot();
      for(let i=0;i<baseline.length;i++)for(const field of ['x','y','width','height'])if(Math.abs(current[i][field]-baseline[i][field])>.1)throw Error(`${width} ${theme} ${kind}: ${baseline[i].name}.${field} changed ${baseline[i][field]} -> ${current[i][field]}`);
     }
    }
   }
  }
  await js("document.body.dataset.workbenchTheme='classic';document.querySelector('[data-kind=images_pdf]').click()");
 });
 await run('all_ten_modes_share_one_sidebar_and_48px_toolbar',async()=>{
  await resize(820,600);
  for(const group of ['recognize','pdf']){
   await js(`document.querySelector('[data-group=${group}]').click()`);
   const kinds=await js(`Array.from(document.querySelectorAll('[data-group-panel=${group}] [data-kind]'),e=>e.dataset.kind)`);
   for(const kind of kinds){
    await js(`document.querySelector('[data-kind=${kind}]').click()`);check(await geometry());
    const valid=await js(`(()=>{const bar=document.querySelector('.tophead').getBoundingClientRect(),health=document.querySelector('.health').getBoundingClientRect();return document.querySelectorAll('aside').length===1 && Array.from(document.querySelectorAll('[data-group-panel=${group}] [data-kind]'),e=>e.getBoundingClientRect()).every(r=>r.y>=bar.y && r.bottom<=bar.bottom && r.x>=bar.x && r.right<=health.x-4)})()`);
    if(!valid)throw Error('Toolbar tabs clipped or overlapping status in '+kind);
   }
  }
  await js("document.querySelector('[data-kind=images_pdf]').click()");
 });
 await resize(1050,720);
 const captures=process.env.OCR_CAPTURE_UI_DIR;
 if(captures)fs.writeFileSync(path.join(captures,'界面预览.png'),(await window.webContents.capturePage()).toPNG());
 await run('dark_layout_and_theme_alignment',async()=>{
  await js("document.querySelector('#themeButton').click();document.querySelector('[data-theme=night]').click();document.querySelector('#themeClose').click()");
  await js('new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))');
  check(await geometry());
  if(captures)fs.writeFileSync(path.join(captures,'界面预览-深色.png'),(await window.webContents.capturePage()).toPNG());
  await js("document.querySelector('#themeButton').click();document.querySelector('[data-theme=classic]').click();document.querySelector('#themeClose').click()");
 });
 await run('eighty_long_files_keep_actions_visible',async()=>{
  const files=Array.from({length:80},(_,i)=>{const p=path.join(fixture,`扫描文档_${String(i+1).padStart(3,'0')}_${'长文件名'.repeat(14)}.png`);fs.copyFileSync(path.join(fixture,'wide.png'),p);return p;});
  setSelection(files);await js("document.querySelector('#chooseButton').click()");
  await wait(()=>js("!document.querySelector('#fileListToggle').hidden"));
  await js("document.querySelector('#fileListToggle').click()");
  const result=await js("({count:document.querySelector('#fileList').children.length,scroll:document.querySelector('#fileList').scrollHeight>document.querySelector('#fileList').clientHeight,minRow:Math.min(...Array.from(document.querySelectorAll('#fileList li'),e=>e.getBoundingClientRect().height)),maxTitle:Math.max(...Array.from(document.querySelectorAll('[title]'),e=>e.title.length))})");
  if(result.count!==80||!result.scroll||result.minRow<34||result.maxTitle>40)throw Error(JSON.stringify(result));
  check(await geometry());
  const listWidth=await js("document.querySelector('#fileList').clientWidth");
  for(const theme of ['classic','sage','sand','mist','lavender','rose','night','graphite','pine','plum']){
   await js(`document.body.dataset.workbenchTheme=${JSON.stringify(theme)};document.querySelector('#fileList').scrollTop=document.querySelector('#fileList').scrollHeight`);
   const bottom=await js("(()=>{const e=document.querySelector('#fileList'),r=e.getBoundingClientRect(),last=e.lastElementChild.getBoundingClientRect();return {width:e.clientWidth,scrolled:e.scrollTop>0,reachedEnd:Math.abs(e.scrollHeight-e.clientHeight-e.scrollTop)<2,lastVisible:last.bottom<=r.bottom+1 && last.top>=r.top,horizontal:e.scrollWidth>e.clientWidth}})()");
   if(bottom.width!==listWidth||!bottom.scrolled||!bottom.reachedEnd||!bottom.lastVisible||bottom.horizontal)throw Error('List scroll/width failed in '+theme+': '+JSON.stringify(bottom));
   check(await geometry());
  }
  await js("document.body.dataset.workbenchTheme='classic';document.querySelector('#fileList').scrollTop=0");
  if(captures)fs.writeFileSync(path.join(captures,'滚动条预览.png'),(await window.webContents.capturePage()).toPNG());
  await js("document.querySelector('#fileList li button').click()");
  if(!await js("document.querySelector('#fileList').children.length===79"))throw Error('Remove did not update list');
 });
 await run('long_insert_list_keeps_execution_anchored',async()=>{
  await js("document.querySelector('[data-kind=insert_images]').click()");
  const images=fs.readdirSync(fixture).filter(n=>n.startsWith('扫描文档_')).map(n=>path.join(fixture,n));
  setSelection([path.join(fixture,'native.pdf'),...images]);await js("document.querySelector('#addInsertFiles').click()");
  await wait(()=>js("document.querySelector('#insertRows').children.length===81"));
  check(await geometry());
  const scrolling=await js("(()=>{const e=document.querySelector('.source-body');return e.scrollHeight>e.clientHeight})()");if(!scrolling)throw Error('Insert settings do not scroll independently');
 });
 await run('switching_functions_clears_old_files_and_reselection_converts',async()=>{
  await js("document.querySelector('#sourceBody').scrollTop=300;document.querySelector('[data-kind=insert_images]').click()");
  if(!await js("document.querySelector('#insertRows').children.length===81 && document.querySelector('#sourceBody').scrollTop>0"))throw Error('Clicking current function lost selection or position');
  for(const mode of ['images_pdf','insert_images']){
   await js(`document.querySelector('[data-kind=${mode}]').click()`);
   if(!await js("document.querySelector('#insertRows').children.length===0 && document.querySelector('#fileList').children.length===0 && document.querySelector('#selectedFile').hidden && !document.querySelector('#dropzone').hidden && document.querySelector('#startButton').disabled && document.querySelector('#sourceBody').scrollTop===0"))throw Error('Stale input or scroll position after switching to '+mode);
  }
  setSelection([path.join(fixture,'native.pdf'),path.join(fixture,'wide.png')]);await js("document.querySelector('#addInsertFiles').click()");
  await wait(()=>js("!document.querySelector('#startButton').disabled"));
  await js("document.querySelector('[data-kind=insert_images]').click()");
  if(!await js("document.querySelector('#insertRows').children.length===2 && !document.querySelector('#startButton').disabled"))throw Error('Repeated current tab click cleared new input');
  await js("document.querySelector('#startButton').click()");
  await wait(()=>js("['success','error'].includes(document.querySelector('#statusText').dataset.state)"));
  if(!await js("document.querySelector('#statusText').dataset.state==='success'"))throw Error('Reselected input could not convert');
  await js("document.querySelector('[data-group=recognize]').click()");
  if(!await js("document.querySelector('#selectedFile').hidden && document.querySelector('#startButton').disabled && document.querySelector('#openButton').hidden && document.querySelector('#insertRows').children.length===0"))throw Error('Sidebar group switch left stale input/result');
  check(await geometry());
 });
 await run('error_explains_recovery_and_keeps_technical_detail',async()=>{
  await js("document.querySelector('[data-group=recognize]').click();document.querySelector('[data-kind=word]').click()");
  setSelection([path.join(fixture,'broken.pdf')]);await js("document.querySelector('#chooseButton').click()");
  await wait(()=>js("!document.querySelector('#startButton').disabled"));await js("document.querySelector('#startButton').click()");
  await wait(()=>js("document.querySelector('#statusText').dataset.state==='error'"));
  if(!await js("!document.querySelector('#errorDetails').hidden && !document.querySelector('#errorDetails').open && document.querySelector('#errorTechnical').textContent.length>0"))throw Error('Missing persistent technical details');
  await js("document.querySelector('#errorDetails summary').click()");check(await geometry());
 });
};
