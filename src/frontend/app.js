/* 音频工坊 · 本地 WebView2 界面 */
(function () {
  'use strict';
  const $ = id => document.getElementById(id);
  const S = { files:new Map(), profiles:[], settings:{}, tasks:[], filter:'all',
    busy:false, importing:false, ready:false, defaultDir:'', formats:new Map(), lastMP3:'' };
  const ESC_MAP = { '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;' };
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ESC_MAP[c]);
  const icon = id => `<svg class="ico" aria-hidden="true" viewBox="0 0 24 24"><use href="#${id}"/></svg>`;
  document.querySelectorAll('[data-icon]').forEach(el => el.outerHTML = icon(el.dataset.icon));
  const heights = [2,4,9,4,12,21,14,8,23,39,21,12,35,54,29,16,22,40,18,7,12,34,22,11,18,12,4,7,3];
  $('soundbars').setAttribute('d', Array.from({length:57}, (_,i) => {
    const h = heights[Math.min(i,56-i)];
    return `M${4+i*7} ${92-h}v${2*h}`;
  }).join(''));
  document.documentElement.style.setProperty('--arrow',
    `url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='16' height='16'%3E%3Cpath d='m4 6 4 4 4-4' stroke='%238496b8' stroke-width='1.6' fill='none'/%3E%3C/svg%3E")`);

  async function request(path, body) {
    const options = body === undefined ? {} : body instanceof FormData
      ? { method:'POST', body }
      : { method:'POST', headers:{'Content-Type':'application/json','X-AudioWorkshop':'update'}, body:JSON.stringify(body) };
    const r = await fetch(path, options);
    const data = await r.json();
    if (path==='/api/qishui' && !data.ok) return data;
    if (!r.ok || data.error || data.ok === false)
      throw new Error(data.error || '操作未完成，请刷新任务状态或检查路径');
    return data;
  }
  const post = (path,body={}) => request('/api/'+path, body);
  function toast(message, type='') {
    const d = document.createElement('div');
    d.className = 'toast ' + type;
    d.textContent = message;
    d.onclick = () => d.remove();
    $('toastWrap').append(d);
    setTimeout(d.onclick, type === 'err' ? 8000 : 2600);
  }
  function report(e) { toast(e.message || '无法连接本地服务', 'err'); }
  function details(title, message) {
    $('detailTitle').textContent = title;
    $('detailText').textContent = message;
    $('details').showModal();
  }
  $('dismiss').onclick = () => $('details').close();
  const fmtSize = n => !n ? '—' : n < 1024 ? n+' B' : n < 1048576
    ? (n/1024).toFixed(1)+' KB' : n < 1073741824
    ? (n/1048576).toFixed(2)+' MB' : (n/1073741824).toFixed(2)+' GB';
  const duration = s => Math.floor(s/60) + ':' + String(Math.floor(s%60)).padStart(2,'0');
  const fmtTime = s => !s ? '—' : s < 60 ? s.toFixed(1)+' s' : duration(s);
  const tabs = [...document.querySelectorAll('.tab')];
  function go(page) {
    const current = tabs.find(t=>!t.hidden && t.dataset.page===page) || tabs[0];
    for (const t of tabs) {
      const active = t === current;
      t.classList.toggle('active', active);
      t.setAttribute('aria-current',active ? 'page':'false');
      $('page-'+t.dataset.page).classList.toggle('active',active);
    }
    $('pageTitle').textContent = current.title;
    document.querySelector('main').scrollTop = 0;
    if (current.dataset.page === 'queue') { renderQueue(); startPolling(); }
  }
  for (const t of tabs) {
    t.title = t.querySelector('span').textContent;
    t.setAttribute('aria-label',t.title);
    t.onclick = () => go(t.dataset.page);
  }
  $('toConvert').onclick = $('prefsBack').onclick = () => go('convert');
  $('advanced').onclick = () => go('settings');
  function theme(value) {
    const light = value==='light';
    document.documentElement.classList.toggle('light',light);
    $('theme').innerHTML = icon(light?'moon':'sun');
    $('theme').title = light?'切换深色模式':'切换浅色模式';
  }
  $('theme').onclick = async () => {
    if (!S.ready) return;
    const value = document.documentElement.classList.contains('light')?'dark':'light';
    $('theme').disabled = true;
    theme(value);
    try { await post('settings',{theme:value}); S.settings.theme=value; }
    catch(e) { theme(S.settings.theme); report(e); }
    finally { $('theme').disabled=false; }
  };

  // 原生文件选择和拖放都按路径索引。只探测新增的文件，分批更新时长。
  const pathKey = path => path.replace(/\//g,'\\').toLowerCase();
  const bridge = () => window.chrome?.webview?.hostObjects?.bridge;
  window.__addFilesFromHost = function(items, probed=false) {
    if (!items?.length) return;
    const need = [];
    for (const f of items) {
      if (!f?.path || S.files.has(pathKey(f.path))) continue;
      const file = { ...f, name:f.name || f.path.split(/[\\/]/).pop(), size:Number(f.size)||0 };
      S.files.set(pathKey(file.path),file);
      if (!probed && !file.duration) need.push(file);
    }
    if(!S.importing) go('convert');
    renderFiles();
    if (need.length) enrich(need).catch(report);
  };
  async function enrich(files) {
    for(let i=0;i<files.length;i+=24) {
      const batch = files.slice(i,i+24).filter(f=>S.files.get(pathKey(f.path))===f);
      if (!batch.length) continue;
      const r = await post('add-files',{paths:batch.map(f=>f.path)});
      for (const f of r.files) {
        const file = S.files.get(pathKey(f.path));
        if (!file) continue;
        Object.assign(file,f);
        if(file.meta) file.meta.textContent = description(file);
      }
      updateStats();
    }
  }
  async function pick() {
    if(S.importing || S.busy || S.picking) return;
    S.picking=true;
    try {
      const br=bridge();
      const files = br ? JSON.parse(await br.PickFiles() || '[]') : (await post('pick-files')).files;
      window.__addFilesFromHost(files,!br);
    } catch(e) { report(e); }
    finally { S.picking=false; }
  }
  $('dropzone').onclick = $('addMore').onclick = pick;
  document.addEventListener('keydown',e=>{
    if (e.ctrlKey && e.key.toLowerCase()==='o' && !$('details').open) {
      e.preventDefault();
      if (!e.repeat) pick();
    }
  });
  const filesCard = document.querySelector('.files');
  let dragDepth=0;
  document.addEventListener('dragenter', e=>{
    e.preventDefault();
    if (++dragDepth===1) filesCard.classList.add('over');
  });
  document.addEventListener('dragover', e=>{ e.preventDefault(); e.dataTransfer.dropEffect='copy'; });
  function resetDrag() { dragDepth=0; filesCard.classList.remove('over'); }
  document.addEventListener('dragleave', ()=>{ if (--dragDepth<=0) resetDrag(); });
  document.addEventListener('drop',async e=>{
    e.preventDefault();
    resetDrag();
    if (S.importing || S.busy || $('details').open) return;
    const all = Array.from(e.dataTransfer.files);
    const files = all.filter(f=>f.size>0 && f.size<512*1024*1024-4096);
    if (!files.length || files.length<all.length)
      toast('已跳过文件夹、空文件或超大文件。超过 512 MB 的文件请用“选择文件”。','err');
    if (!files.length) return;
    go('convert');
    S.importing=true;
    updateStats();
    // 后端会在内存中拆分 multipart，限制单批大小，避免一次读入整批音频。
    let completed=0;
    try {
      while (completed<files.length) {
        const form=new FormData();
        let count=0, bytes=0;
        for (let i=completed;i<files.length && count<20;i++){
          const f=files[i];
          if(count && bytes+f.size>32*1024*1024) break;
          form.append('files',f,f.name);
          bytes+=f.size;
          count++;
        }
        $('importHint').textContent=`正在导入  ${completed} / ${files.length}`;
        const r=await post('upload',form);
        window.__addFilesFromHost(r.files,true);
        completed+=count;
      }
    } catch(e) { report(e); }
    finally { S.importing=false; updateStats(); }
  });
  const description=f=>[fmtSize(f.size),f.duration ? duration(f.duration) : ''].filter(Boolean).join('   ·   ');
  function updateStats() {
    let bytes=0;
    for(const f of S.files.values()) bytes+=f.size;
    const n=S.files.size;
    $('fileStats').textContent=`${n} 个文件  ·  ${fmtSize(bytes)}`;
    $('btnStart').disabled=!n || !S.ready || S.busy || S.importing;
    $('btnStart').querySelector('span').textContent=S.busy?'正在提交…':n?`开始转换（${n}）`:'开始转换';
    $('addMore').disabled=$('btnClear').disabled=S.busy||S.importing;
    $('importHint').hidden=!S.importing;
  }
  function renderFiles(){
    const has=!!S.files.size;
    $('dropzone').hidden=$('allFormats').hidden=has;
    $('fileList').hidden=$('fileFoot').hidden=$('addMore').hidden=!has;
    const list=$('fileList');
    const rows=document.createDocumentFragment();
    for(const [key,f] of S.files){
      if(f.meta) continue;
      const row=document.createElement('div');
      row.className='list-item';
      row.innerHTML=`<span class="file-icon">${icon('note')}</span><div class="grow"><div class="name" title="${esc(f.path)}">${esc(f.name)}</div><span class="meta"></span></div><button class="icon-btn rm" title="移除文件">${icon('close')}</button>`;
      f.meta=row.querySelector('.meta');
      f.meta.textContent=description(f);
      row.querySelector('button').onclick=()=>{
        if(S.busy||S.importing) return;
        S.files.delete(key);row.remove();renderFiles();
      };
      rows.append(row);
    }
    list.append(rows);
    updateStats();
  }
  $('btnClear').onclick=()=>{S.files.clear();$('fileList').replaceChildren();renderFiles();};

  // 显示编码器实际生效的预设，保留最近选择的 MP3 码率。
  const shortLabels = {mp3_320:'320 kbps · 高音质',mp3_192:'192 kbps · 标准',mp3_128:'128 kbps · 节省空间',
    mp3_vbr:'VBR q4 · 可变码率',mp3_car:'128 kbps · 车载兼容',flac:'无损压缩',m4a:'AAC · 256 kbps',ogg:'Vorbis · q6',opus:'128 kbps · 48 kHz'};
  function label(p) {
    if (p.key==='wav') return 'PCM · '+$('setDepth').querySelector(`option[value="${S.settings.wavBitDepth}"]`)?.textContent;
    return shortLabels[p.key] || p.label;
  }
  function choose(key) {
    const p=S.profiles.find(x=>x.key===key)||S.profiles[0];
    if(!p) return;
    const presets=S.formats.get(p.ext);
    for(const b of $('formats').children) b.setAttribute('aria-pressed',String(b.dataset.ext===p.ext));
    $('quality').textContent=presets.length>1?'音质':'编码参数';
    $('selFormat').replaceChildren(...presets.map(x=>new Option(label(x),x.key)));
    $('selFormat').value=p.key;
    $('selFormat').disabled=presets.length===1;
    $('selFormat').onchange=()=>{S.lastMP3=$('selFormat').value;};
    if(p.ext==='.mp3') S.lastMP3=p.key;
  }
  function fillFormats() {
    for(const p of S.profiles) {
      if(!S.formats.has(p.ext)) S.formats.set(p.ext,[]);
      S.formats.get(p.ext).push(p);
    }
    for (const [ext,presets] of S.formats) {
      const b=document.createElement('button');
      b.dataset.ext=ext;
      b.textContent=ext.slice(1).toUpperCase();
      b.insertAdjacentHTML('beforeend',icon('check'));
      b.onclick=()=>choose(ext==='.mp3'&&S.lastMP3 || presets[0].key);
      $('formats').append(b);
    }
    for(const id of ['setFormat','qsFormat']){
      $(id).replaceChildren(...S.profiles.map(p=>new Option(p.key==='wav'?'WAV（PCM）':p.label,p.key)));
      $(id).value=S.settings.format;
      if(!$(id).value) $(id).selectedIndex=0;
    }
    choose(S.settings.format);
  }
  function browse(id) {
    return async ()=>{
      try {
        const br=bridge();
        const path=br ? await br.PickDir() : (await post('pick-dir')).dir;
        if(path) $(id).value=path;
      } catch(e) { report(e); }
    };
  }
  $('btnBrowse').onclick=browse('inpOutDir');
  $('setBrowse').onclick=browse('setOutDir');
  function openPath(path) { if(path) post('open',{path}).catch(report); }
  $('showDir').onclick=()=>openPath($('inpOutDir').value.trim() || S.settings.outputDir || S.defaultDir);
  $('btnStart').onclick=async ()=>{
    if($('btnStart').disabled) return;
    S.busy=true;updateStats();
    try {
      const r=await post('start',{files:Array.from(S.files.values(),f=>f.path),
        format:$('selFormat').value,outputDir:$('inpOutDir').value.trim()});
      if(r.skipped) toast(`${r.skipped} 个文件无法读取，已跳过`,'err');
      if(r.count) { S.filter='all';go('queue'); }
    } catch(e) { report(e); }
    finally { S.busy=false;updateStats(); }
  };

  // 单次请求结束后再调度下一次。空队列和已结束的队列不轮询。
  let timer, fetching=false, requested=false, offline=false;
  function startPolling(){
    clearTimeout(timer);
    if(fetching) {requested=true;return;}
    timer=setTimeout(refreshQueue,0);
  }
  async function refreshQueue(){
    fetching=true;
    let delay=0;
    try{
      const r=await request('/api/queue');
      S.tasks=r.tasks||[];
      const {running=0,pending=0,done=0,failed=0,cancelled=0}=r.stats||{};
      const active=running+pending;
      $('badge').hidden=!active;
      $('badge').textContent=active;
      $('qStats').textContent=`共 ${S.tasks.length} 个任务　·　进行中 ${active}　·　完成 ${done}　·　失败 ${failed}　·　取消 ${cancelled}`;
      $('btnCancelAll').disabled=!active;
      $('btnClearDone').disabled=!(done+failed+cancelled);
      if ($('page-queue').classList.contains('active')) renderQueue();
      if(active) delay=document.hidden ? 1600 : 450;
      if(offline) {offline=false; engineStatus();}
    }catch(e){
      if(!offline) toast('暂时无法读取任务，正在重连…','err');
      offline=true;
      $('stEngine').classList.remove('ok');
      $('stEngine').textContent='正在重连';
      delay=3000;
    }finally{
      fetching=false;
      if(requested) {requested=false;startPolling();}
      else if(delay) timer=setTimeout(refreshQueue,delay);
    }
  }
  const isActive=t=>t.state==='running'||t.state==='pending';
  const labels={pending:'等待中',running:'转换中',done:'已完成',failed:'失败',cancelled:'已取消'};
  const rows=new Map();
  function renderQueue(){
    for(const b of $('filters').children) b.classList.toggle('active',b.dataset.filter===S.filter);
    const visible=S.tasks.filter(t=>S.filter==='all'||(S.filter==='active'?isActive(t):S.filter===t.state));
    const body=$('qBody');
    const ids=new Set(visible.map(t=>t.id));
    for(const [id,row] of rows) {
      if(!ids.has(id)) {row.remove();rows.delete(id);}
    }
    const fragment=document.createDocumentFragment();
    for(const t of visible) {
      let row=rows.get(t.id);
      if(!row) {
        row=document.createElement('tr');
        rows.set(t.id,row);
        fragment.append(row);
      }
      const pct=t.state==='done'?100:t.state==='running'?Math.min(99,Math.max(0,Math.floor(t.progress||0))):0;
      const sig=[t.state,pct,t.elapsed].join('-');
      if(row.dataset.sig===sig) continue;
      row.dataset.sig=sig;
      row.className=t.state;
      const profile=S.profiles.find(p=>p.key===t.profile);
      const meta=t.error || (profile ? profile.ext.slice(1).toUpperCase() : '')+(t.size?' · '+fmtSize(t.size):'');
      const action=isActive(t)?'取消':t.state==='done'?'打开位置':t.state==='failed'?'查看原因':'';
      row.innerHTML=`<td><div class="name" title="${esc(t.src)}">${esc(t.name)}</div><div class="meta ellipsis" title="${esc(t.error||t.dst)}">${esc(meta)}</div></td>
        <td><div class="progress"><progress max="100" value="${pct}"></progress>${pct}%</div></td>
        <td><span class="tag ${esc(t.state)}">${labels[t.state]||'未知'}</span></td>
        <td>${fmtTime(t.elapsed)}</td>
        <td>${action ? `<button data-task="${Number(t.id)}" class="quiet">${action}</button>` : '—'}</td>`;
    }
    body.append(fragment);
    $('qEmpty').hidden=!!visible.length;
    $('qEmpty').querySelector('span').textContent=S.tasks.length?'此分类下暂无任务':'暂无转换任务';
    $('toConvert').hidden=!!S.tasks.length;
  }
  $('filters').onclick=e=>{
    if(e.target.dataset.filter) { S.filter=e.target.dataset.filter;renderQueue(); }
  };
  async function changeQueue(path,data) {
    try { await post(path,data); }
    catch(e) { report(e); }
    finally { startPolling(); }
  }
  $('qBody').onclick=e=>{
    const task=S.tasks.find(t=>t.id===Number(e.target.dataset.task));
    if(!task) return;
    if(isActive(task)) changeQueue('cancel',{id:task.id});
    if(task.state==='done') openPath(task.dst);
    if(task.state==='failed') details('转换失败',[task.name,task.error,task.stderr].filter(Boolean).join('\n\n'));
  };
  $('btnCancelAll').onclick=()=>changeQueue('cancel-all');
  $('btnClearDone').onclick=()=>{S.filter='all';changeQueue('clear-done');};

  function displaySettings(s) {
    $('setFormat').value=s.format;
    $('setOutDir').value=s.outputDir||'';
    $('setConc').value=s.concurrency;
    $('setMeta').value=s.keepMetadata===false?'0':'1';
    $('setNorm').value=s.volumeNormalize?'1':'0';
    $('setCh').value=String(s.channels??-1);
    $('setDepth').value=s.wavBitDepth||'s16le';
    $('setRate').value=s.sampleRate||'source';
  }
  $('prefs').onsubmit=async e=>{
    e.preventDefault();
    if (!S.ready || $('btnSaveSettings').disabled) return;
    $('btnSaveSettings').disabled=true;
    try {
      const old=S.settings;
      const r=await post('settings',{
        format:$('setFormat').value,outputDir:$('setOutDir').value.trim(),concurrency:Number($('setConc').value),
        keepMetadata:$('setMeta').value==='1',volumeNormalize:$('setNorm').value==='1',channels:Number($('setCh').value),
        wavBitDepth:$('setDepth').value,sampleRate:$('setRate').value
      });
      S.settings=r.settings;
      displaySettings(S.settings);
      const changed=old.format!==S.settings.format;
      choose(changed ? S.settings.format : $('selFormat').value);
      if(changed) $('qsFormat').value=S.settings.format;
      if(old.outputDir!==S.settings.outputDir) $('inpOutDir').value=S.settings.outputDir;
      $('inpOutDir').placeholder=S.settings.outputDir||S.defaultDir;
      toast('已保存设置');
    } catch(e) { report(e); }
    finally { $('btnSaveSettings').disabled=false; }
  };

  // 分享记录中的外部文本统一转义。
  const qsResults=[];
  function renderQs(){
    $('qsResult').innerHTML=qsResults.map(r=>`<div class="list-item">
      <span class="name grow" title="${esc(r.dst||r.error)}">${esc(r.title||r.error||'未命名')}</span>
      <span class="meta">${r.size?fmtSize(r.size):''}</span>
      <span class="tag ${r.ok?'done':'fail'}">${r.ok?'已加入队列':'失败'}</span>
      ${r.ok&&r.dst?`<button class="quiet" data-p="${esc(r.dst)}">打开位置</button>`:''}</div>`).join('');
  }
  $('qsResult').onclick=e=>openPath(e.target.dataset.p);
  async function runQishui() {
    if ($('btnQsRun').disabled) return;
    const url = ($('qsUrl').value || '').trim();
    if (!url) { toast('请粘贴汽水音乐分享链接', 'err'); return; }
    if (!/^https?:\/\//i.test(url)) { toast('链接要以 http 开头', 'err'); return; }

    const btn = $('btnQsRun'), hint = $('qsHint');
    btn.disabled = true;
    hint.textContent = '解析中…（首次可能较慢）';

    try {
      const r = await post('qishui', { url, format: $('qsFormat').value });
      if (r.ok) {
        hint.textContent = '已加入转换队列';
        qsResults.unshift({ ok: true, title: r.title, size: r.size, dst: r.dst, taskId: r.taskId });
        toast('已加入队列：' + r.title, 'ok');
        $('qsUrl').value = '';
        renderQs();
        S.filter='all';startPolling();
        setTimeout(() => document.querySelector('.tab[data-page="queue"]').click(), 600);
      } else {
        hint.textContent = '';
        const msg = (r.stage === 'parse' ? '解析失败：' : '下载失败：') + (r.error || '未知错误');
        qsResults.unshift({ ok: false, title: '失败', error: r.error });
        renderQs();
        toast(msg, 'err');
      }
    } catch (e) {
      hint.textContent = '';
      toast('请求失败: ' + e.message, 'err');
    } finally {
      btn.disabled = false;
      setTimeout(() => { if (hint) hint.textContent = ''; }, 3000);
    }
  }

  const btnQs = $('btnQsRun');
  if (btnQs) btnQs.addEventListener('click', runQishui);
  const qsInput = $('qsUrl');
  if (qsInput) qsInput.addEventListener('keydown', e => { if (e.key === 'Enter') runQishui(); });



  function setupUpdates(st) {
    const check=$('checkUpdate'),download=$('downloadUpdate'),reveal=$('revealUpdate');
    const notes=$('updateNotes'),progress=$('updateProgress');
    const desktop=st.variant==='desktop';
    let offer=null, busy=false, file='';
    const repo=st.updateRepo;
    $('updateRepo').textContent=repo;
    check.disabled=!repo;
    $('copyRelease').onclick=async()=>{
      const url='https://github.com/'+repo+'/releases/latest';
      try { await navigator.clipboard.writeText(url); toast('发布页链接已复制'); }
      catch { details('GitHub 发布页',url); }
    };
    function status(title,message,kind='') {
      $('updateTitle').textContent=title;
      $('updateTitle').className=kind;
      $('updateMessage').textContent=message;
    }
    function lock(value) {
      busy=check.disabled=download.disabled=value;
      check.querySelector('span').textContent=value?'请稍候':'检查更新';
    }
    check.onclick=async()=>{
      if(busy)return;
      lock(true);offer=null;
      download.hidden=reveal.hidden=progress.hidden=notes.hidden=true;
      status('正在检查更新…','连接 GitHub Releases');
      try{
        const data=await post('update/check');
        if(!data.available) {
          if (data.ahead) {
            status('本地版本较新','当前 v'+data.current+'  ·  GitHub 正式版 v'+data.version+'（本地高于正式版）','good');
          } else {
            status('已是最新版本','当前 v'+data.current+'  ·  GitHub 正式版 v'+data.version,'good');
          }
          return;
        }
        offer=data;
        status('发现新版本 v'+data.version,(desktop?'桌面版补丁':'Windows 公开版')+'  ·  '+fmtSize(data.size),'new');
        notes.textContent=data.notes;notes.hidden=!data.notes;
        download.hidden=false;
      } catch(e) { status('检查更新失败',e.message,'err'); }
      finally {lock(false);}
    };
    download.onclick=async()=>{
      if(busy||!offer)return;
      lock(true);download.hidden=true;
      progress.hidden=false;progress.max=offer.size;progress.value=0;
      status('正在下载 v'+offer.version,'下载完成后将校验 SHA-256');
      let done=false;
      async function tick(){
        if(done)return;
        try{
          const p=await request('/api/update/progress');
          if(!done && p.total===offer.size){
            progress.value=p.received;
            $('updateMessage').textContent=fmtSize(p.received)+' / '+fmtSize(p.total);
          }
        }catch{}
        if(!done)setTimeout(tick,400);
      }
      const timer=setTimeout(tick,300);
      try{
        const r=await post('update/download',{version:offer.version});
        file=r.path;
        status('下载完成 · SHA-256 校验通过',file,'good');
        notes.hidden=false;
        notes.textContent=desktop
          ?'等待转换完成并退出音频工坊。备份程序后，将压缩包内的 src 和 build 文件夹解压到原程序目录，合并同名文件夹并替换文件，再重新打开。'
          :'等待转换完成并退出程序。解压到新目录，运行 Start.cmd。要保留偏好，可复制原目录中的 data/settings.json。';
        reveal.hidden=false;
      }catch(e){status('下载失败',e.message,'err');download.hidden=false;}
      finally{done=true;clearTimeout(timer);progress.hidden=true;lock(false);}
    };
    reveal.onclick=()=>openPath(file);
  }

  function engineStatus(){
    $('stEngine').textContent=S.ready?'引擎就绪':'引擎不可用';
    $('stEngine').classList.toggle('ok',S.ready);
  }
  async function init(){
    const st=await request('/api/state');
    document.querySelector('[data-page="qishui"]').hidden=!st.qishui;
    if (st.qishui) $('aboutNetwork').textContent+=' 汽水音乐功能需要联网。';
    setupUpdates(st);
    S.profiles=st.profiles||[];
    S.settings=st.settings||{};
    S.defaultDir=st.defaultOutputDir||'';
    theme(S.settings.theme);
    if(!S.profiles.some(p=>p.key===S.settings.format)) S.settings.format=S.profiles[0]?.key;
    $('verLabel').textContent=$('abVer').textContent='v'+st.version;
    $('stEngine').title=$('abEngine').textContent=st.engine||'—';
    $('abDataDir').textContent=st.dataDir;
    for(const id of ['setOutDir','inpOutDir']) {
      $(id).onmouseenter=()=>{ $(id).title=$(id).value||$(id).placeholder; };
    }
    $('setOutDir').placeholder=S.defaultDir;
    $('inpOutDir').value=S.settings.outputDir||'';
    $('inpOutDir').placeholder=S.settings.outputDir||S.defaultDir;
    displaySettings(S.settings);
    fillFormats();
    const formats=[...S.formats.keys()].map(x=>x.slice(1).toUpperCase()).join('、');
    $('abFormats').textContent=`${formats}（${S.profiles.length} 种预设）`;
    $('allFormats').onclick=()=>details('支持格式','输出格式\n'+formats+'\n\n可识别的输入扩展名\n'+(st.inputExts||[]).join('  '));
    S.ready=!!S.profiles.length && !!st.engine && st.engine!=='unknown';
    engineStatus();
    renderFiles();
    go(new URLSearchParams(location.search).get('page'));
    startPolling();
  }
  init().catch(e=>{engineStatus();report(e);});
})();
