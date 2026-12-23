const $=s=>document.querySelector(s);
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fs=s=>s==null?'–':s.toFixed(1)+' s';
let API='',jobs=[],file=null,bm={},bmOK=true,lastDone='',online=false;
async function j(p){const r=await fetch(API+p);if(!r.ok)throw new Error(r.status);return r.json()}
function setOn(b){online=b;const e=$('#on');e.textContent=b?'Pi online':'Offline';e.className='pill'+(b?' on':'')}

async function refresh(){
  try{jobs=await j('/api/jobs');setOn(true)}catch{setOn(false)}
  try{bm=await j('/api/benchmarks');bmOK=true}catch{bmOK=false}
  drawRun();drawQ();
  const sig=jobs.filter(x=>x.status==='Completed').map(x=>x.id+x.power_w+x.cpu_avg).join()+JSON.stringify(bm);
  if(sig!==lastDone&&!(document.activeElement&&document.activeElement.closest('#bt'))){lastDone=sig;buildSel()}
}
async function tick(){await refresh();setTimeout(tick,jobs.some(x=>x.status==='Pending'||x.status==='Processing')?1000:3000)}

function drawRun(){
  const r=jobs.find(x=>x.status==='Processing'),p=jobs.filter(x=>x.status==='Pending').length;
  $('#run').innerHTML=r?`<div class="row"><b>${esc(r.original_filename)}</b><span class="tag">${r.mode.toUpperCase()}</span></div>
  <div class="bar" role="progressbar" aria-valuenow="${r.progress}" aria-valuemin="0" aria-valuemax="100"><i style="width:${r.progress}%"></i></div>
  <div class="meta"><span>${r.progress.toFixed(1)}%</span><span>${r.fps.toFixed(1)} FPS</span><span>${fs(r.elapsed_sec)} elapsed</span><span>Length ${fs(r.duration_sec)}</span><span>${p} waiting</span></div>`
  :`<p class="empty">${online?(p?p+' job(s) waiting for the worker.':'No job is running. Upload a video to start.'):'Cannot reach the server. Check the SSH tunnel and the service on the Pi.'}</p>`;
}
const spec=x=>(x.height?x.height+'p':'gốc')+' · '+(x.bitrate_k?x.bitrate_k+' kbps':'bitrate mặc định');
const key=x=>x.original_filename+' · '+spec(x)+(x.trim_start||x.trim_end!=null?' · cắt '+(x.trim_start||0)+'–'+(x.trim_end??'hết')+'s':'');
const cl=x=>x.trim_start||x.trim_end!=null?`<br><small>Clip ${ft(x.trim_start||0)} to ${x.trim_end!=null?ft(x.trim_end):'end'}</small>`:'';
let showAll=false;const KEEP=6;
function drawQ(){
  // Running and waiting jobs are always shown; of the finished ones only the newest few, unless 'Show all'
  const act0=x=>x.status==='Processing'||x.status==='Pending',old=jobs.filter(x=>!act0(x));
  const hide=showAll?new Set():new Set(old.slice(Math.max(0,KEEP-jobs.filter(act0).length)).map(x=>x.id));
  const list=jobs.filter(x=>!hide.has(x.id));
  $('#more').hidden=jobs.length<=KEEP;$('#more').textContent=showAll?'Show fewer':'Show all '+jobs.length+' jobs';
  $('#q').innerHTML=jobs.length?list.map(x=>{
    const act=x.status==='Completed'?`<button class="lk" data-p="${x.id}">Play</button> · <a class="lk" href="${esc(API)}/api/download/${x.id}?download=true">Download</a>`
      :x.status==='Failed'?`<button class="lk" data-e="${x.id}">View error</button>`:x.status==='Processing'?'Encoding…':'Waiting';
    const pr=x.status==='Processing'?x.progress.toFixed(0)+'%':x.status==='Completed'?'100%':'–';
    return `<tr><td>#${x.id.slice(0,6)}</td><td class="n">${esc(x.original_filename)}<br><small>${spec(x)}${x.size_mb?' · '+x.size_mb+' MB':''}</small>${cl(x)}</td><td>${x.mode.toUpperCase()}</td><td><span class="st ${x.status}">${x.status}</span></td><td>${pr}</td><td>${act}</td></tr>`}).join('')
    :`<tr><td colspan="6" class="empty">No jobs yet.</td></tr>`;
  $('#qc').textContent=jobs.length+(jobs.length===1?' job':' jobs');
}
$('#more').onclick=()=>{showAll=!showAll;drawQ()};
$('#q').onclick=e=>{
  const p=e.target.dataset.p,er=e.target.dataset.e;
  if(p){const x=jobs.find(k=>k.id===p);$('#vid').src=API+'/api/download/'+p;$('#vid').play().catch(()=>{});
    $('#pt').textContent=`#${p.slice(0,6)} · ${x.original_filename} · ${x.mode.toUpperCase()}`;const d=$('#dl');d.hidden=false;d.href=API+'/api/download/'+p+'?download=true'}
  if(er){const x=jobs.find(k=>k.id===er),b=$('#eb');b.hidden=false;b.textContent=x.error_message||'No error message recorded.'}
};

async function metrics(){
  try{
    const m=await j('/api/metrics'),t=m.temperature_c,s=m.storage;
    const set=(a,v,t2,pct)=>{$('#'+a+'v').textContent=t2;$('#'+a+'b').style.width=Math.max(0,Math.min(100,pct))+'%'};
    set('t',t,t==null?'–':t.toFixed(1)+' °C',(t||0)/85*100);
    $('#tv').className=t>=80?'hot':t>=70?'warm':'';
    set('c',0,m.cpu_percent+'%',m.cpu_percent);
    set('r',0,`${(m.ram_used_mb/1024).toFixed(1)} / ${(m.ram_total_mb/1024).toFixed(1)} GB`,m.ram_percent);
    set('s',0,`${s.free_gb} GB`,s.used_percent);
    $('#sp').textContent=`${s.path} · ${s.used_percent}% of ${s.total_gb} GB used`;
    $('#tw').textContent=m.temperature_warning||'';
    $('#pw').textContent=m.power_w==null?'–':m.power_w.toFixed(2)+' W';
    $('#pm').textContent=(m.power_w==null?'No model for: ':'CPU-load model · ')+m.power_model;
  }catch{}
  setTimeout(metrics,2000);
}

function buildSel(){
  const s=$('#bs'),cur=s.value,names=[...new Set(jobs.filter(x=>x.status==='Completed').map(key))];
  s.innerHTML=names.map(n=>`<option>${esc(n)}</option>`).join('');
  if(names.includes(cur))s.value=cur;
  drawBench();
}
function drawBench(){
  const n=$('#bs').value,pick=m=>jobs.find(x=>x.status==='Completed'&&key(x)===n&&x.mode===m),H=pick('hw'),W=pick('sw');
  if(!n){$('#bt').innerHTML='<tr><td colspan="3" class="empty">Complete a job to start. Run the same video in HW and SW to compare.</td></tr>';$('#sum').textContent='';return}
  const B=x=>(x&&bm[x.id])||{};
  const num=(x,k)=>B(x)[k]!=null?B(x)[k].toFixed(2):'–';
  const col=(x,k,d)=>x&&x[k]!=null?x[k].toFixed(d):'–';
  const en=x=>x&&x.power_w&&x.elapsed_sec?(x.power_w*x.elapsed_sec).toFixed(0):'–';
  const ef=x=>x&&x.power_w?(x.fps/x.power_w).toFixed(2):'–';
  const qb=x=>{if(!x)return '–';const b=B(x),run=b.quality_status==='Running';return `<button class="btn ghost" data-q="${x.id}"${run?' disabled':''}>${run?'Measuring…':b.psnr!=null?'Re-measure':'Measure'}</button>${b.quality_error?`<div class="hint">${esc(b.quality_error)}</div>`:''}`};
  const R=[['Throughput, FPS (tốc độ)',x=>x?x.fps.toFixed(1):'–'],['Total encode time, s (thời gian nén)',x=>x&&x.elapsed_sec!=null?x.elapsed_sec.toFixed(1):'–'],
    ['CPU load, % (tải CPU)',x=>col(x,'cpu_avg',1)],['Pi temperature, °C (nhiệt độ)',x=>col(x,'temp_avg',1)],
    ['Est. power, W (công suất ước lượng)',x=>col(x,'power_w',2)],['Est. energy, J (năng lượng)',en],['FPS per est. W (hiệu suất)',ef],
    ['Output size, MB (dung lượng)',x=>col(x,'size_mb',2)],['PSNR, dB',x=>num(x,'psnr')],['VMAF, score (điểm)',x=>num(x,'vmaf')]];
  $('#bt').innerHTML=R.map(r=>`<tr><td>${r[0]}</td><td>${r[1](H)}</td><td>${r[1](W)}</td></tr>`).join('')+`<tr class="nq"><td>Quality check (PSNR + VMAF)</td><td>${qb(H)}</td><td>${qb(W)}</td></tr>`;
  const sm=$('#sum');
  if(H&&W&&H.elapsed_sec&&W.elapsed_sec){const r=W.elapsed_sec/H.elapsed_sec;sm.textContent=r>=1?`HW finished ${r.toFixed(2)}× faster than SW.`:`HW finished ${(1/r).toFixed(2)}× slower than SW.`}
  else sm.textContent=`Only ${H?'HW':'SW'} has finished for this video. Run it in ${H?'SW':'HW'} mode too to compare.`;
  if(!bmOK)sm.textContent='Backend is missing bench_api.py, so PSNR and VMAF cannot be saved or measured.';
}
$('#bs').onchange=drawBench;
$('#bt').onclick=async e=>{const id=e.target.dataset.q;if(!id)return;e.target.disabled=true;
  try{const r=await fetch(API+'/api/jobs/'+id+'/quality',{method:'POST'});if(!r.ok){let d='Could not start the measurement.';try{d=(await r.json()).detail||d}catch{}throw new Error(d)}await refresh()}
  catch(er){$('#sum').textContent=er.message;e.target.disabled=false}};
$('#csv').onclick=()=>{
  const rows=[...document.querySelectorAll('#bt tr:not(.nq),.bt thead tr')].map(tr=>[...tr.children].map(c=>{return '"'+c.textContent.replace(/"/g,'""')+'"'}).join(','));
  const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([rows.join('\n')],{type:'text/csv'}));a.download='benchmark_'+($('#bs').value||'results')+'.csv';a.click();URL.revokeObjectURL(a.href);
};

$('#rep').onclick=()=>{
  const done=jobs.filter(x=>x.status==='Completed'),v=x=>x==null?'–':x;
  let t='# Benchmark report: HW vs SW transcoding on Raspberry Pi 4\n\nNgày tạo: '+new Date().toLocaleString('vi')+'\n\nCông suất là ước lượng từ tải CPU, không phải số đo. PSNR/VMAF so với video nguồn ở độ phân giải gốc.\n';
  for(const k of new Set(done.map(key))){
    t+='\n## '+k+'\n\n| Mode | FPS | Time (s) | CPU % | Temp °C | Power W (est.) | Energy J (est.) | Size MB | PSNR dB | VMAF |\n|---|---|---|---|---|---|---|---|---|---|\n';
    for(const m of ['hw','sw']){const x=done.find(j=>key(j)===k&&j.mode===m);if(!x)continue;const b=bm[x.id]||{};
      t+='| '+[m.toUpperCase(),x.fps.toFixed(1),v(x.elapsed_sec?.toFixed(1)),v(x.cpu_avg),v(x.temp_avg),v(x.power_w),x.power_w?(x.power_w*x.elapsed_sec).toFixed(0):'–',v(x.size_mb),v(b.psnr),v(b.vmaf)].join(' | ')+' |\n'}
  }
  const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([t],{type:'text/markdown'}));a.download='benchmark_report.md';a.click();URL.revokeObjectURL(a.href);
};

/* trim */
const pv=$('#pv');let dur=null,url=null;
const pt=v=>{v=v.trim().replace(',','.');if(!v)return null;const p=v.split(':');return p.length>3||p.some(x=>x===''||isNaN(x))?NaN:p.reduce((a,x)=>a*60+Number(x),0)};
const ft=v=>{const m=Math.floor(v/60);return m+':'+(v-m*60).toFixed(1).padStart(4,'0')};
const ok=b=>{$('#tsb').disabled=$('#teb').disabled=$('#tpv').disabled=!b};
function trimInfo(){
  const s=pt($('#ts').value),e=pt($('#te').value),i=$('#tinfo');let bad=null;
  if(Number.isNaN(s)||Number.isNaN(e))bad='Use seconds, m:ss or h:mm:ss.';
  else if(s!=null&&s<0)bad='Start must be 0 or later.';
  else if(e!=null&&e<=(s||0))bad='End must be later than start.';
  else if(dur&&s!=null&&s>=dur)bad='Start is past the end of the video.';
  const a=s||0,b=e!=null?(dur?Math.min(e,dur):e):dur;
  i.className='hint'+(bad?' bad':'');
  i.textContent=bad||(s==null&&e==null?'Whole video will be transcoded.':`Only ${ft(a)} to ${b!=null?ft(b):'the end'}${b!=null?' ('+ft(b-a)+' long)':''} will be transcoded.`);
  $('#ri').style.left=dur?Math.min(100,a/dur*100)+'%':'0';
  $('#ri').style.width=dur&&!bad?Math.max(1,(b-a)/dur*100)+'%':'100%';
  return bad?null:{s,e};
}
$('#ts').oninput=$('#te').oninput=trimInfo;
$('#tsb').onclick=()=>{$('#ts').value=ft(pv.currentTime);trimInfo()};
$('#teb').onclick=()=>{$('#te').value=ft(pv.currentTime);trimInfo()};
$('#tpv').onclick=()=>{const t=trimInfo();if(t){pv.currentTime=t.s||0;pv.play()}};
pv.onloadedmetadata=()=>{dur=pv.duration;ok(true);trimInfo()};
pv.onerror=()=>{dur=null;ok(false);$('#tinfo').className='hint';$('#tinfo').textContent='This browser cannot preview this file type. Type the start and end times by hand.'};
pv.ontimeupdate=()=>{const e=pt($('#te').value);if(e&&!Number.isNaN(e)&&!pv.paused&&pv.currentTime>=e)pv.pause()};
$('#vid').onerror=()=>{$('#pt').textContent='The browser could not play this file. Use Download MP4 and open it in a media player.'};

/* upload */
const OK=['.mp4','.mkv','.mov','.avi','.webm'];
function msg(t,c){const m=$('#msg');m.textContent=t;m.className='msg '+(c||'')}
function pickFile(f){
  if(!f)return;const e=(f.name.match(/\.[^.]+$/)||[''])[0].toLowerCase();
  if(!OK.includes(e)){file=null;$('#go').disabled=true;return msg('Unsupported type “'+e+'”. Use '+OK.join(', ')+'.','bad')}
  file=f;if(url)URL.revokeObjectURL(url);url=URL.createObjectURL(f);dur=null;pv.src=url;$('#trim').hidden=false;$('#ts').value=$('#te').value='';ok(true);trimInfo();
  $('#fn').textContent=f.name;$('#fi').textContent=(f.size/1048576).toFixed(1)+' MB';$('#ext').textContent=e.slice(1).toUpperCase();$('#go').disabled=false;msg('Ready to upload.');
}
$('#file').onchange=e=>pickFile(e.target.files[0]);
const dz=$('#dz');
['dragenter','dragover'].forEach(v=>dz.addEventListener(v,e=>{e.preventDefault();dz.classList.add('hot')}));
['dragleave','drop'].forEach(v=>dz.addEventListener(v,e=>{e.preventDefault();dz.classList.remove('hot')}));
dz.addEventListener('drop',e=>pickFile(e.dataTransfer.files[0]));
$('#go').onclick=()=>{
  const chosen=document.querySelector('input[name=m]:checked').value,queue=chosen==='both'?['hw','sw']:[chosen];
  if(!file)return;const fd=new FormData(),b=$('#go'),pb=$('#upb');
  const t=trimInfo();if(!t)return msg('Fix the trim range first.','bad');
  fd.append('file',file);if(t.s)fd.append('start_sec',t.s);if(t.e!=null)fd.append('end_sec',t.e);fd.append('height',$('#res').value);fd.append('bitrate_k',$('#br').value);fd.append('mode',queue.shift());
  b.disabled=true;pb.hidden=false;msg('Uploading…');
  const x=new XMLHttpRequest();x.open('POST',API+'/api/transcode');
  x.upload.onprogress=e=>{if(e.lengthComputable){pb.firstElementChild.style.width=(e.loaded/e.total*100)+'%';msg('Uploading '+Math.round(e.loaded/e.total*100)+'%')}};
  x.onload=()=>{pb.hidden=true;
    if(x.status===201&&queue.length){fd.set('mode',queue.shift());pb.hidden=false;x.open('POST',API+'/api/transcode');x.send(fd);return}
    if(x.status===201){msg('Job queued. Watch its progress above.','ok');file=null;$('#file').value='';$('#fn').textContent='Choose or drop a video';$('#fi').textContent=OK.join(' ');$('#ext').textContent='Video';$('#trim').hidden=true;pv.removeAttribute('src');refresh()}
    else{let d='Upload failed ('+x.status+').';try{d=JSON.parse(x.responseText).detail||d}catch{}msg(d,'bad');b.disabled=false}};
  x.onerror=()=>{pb.hidden=true;b.disabled=false;msg('Cannot reach the server.','bad')};
  x.send(fd);
};
tick();metrics();

// ---- Webcam streaming view ----
(() => {
  const el = id => $('#' + id);
  const players = {};
  let visible = false, generation = 0, busy = false, sessionKey = null;
  let hlsLoad = null;

  function loadHls() {
    if (window.Hls) return Promise.resolve(window.Hls);
    if (!hlsLoad) {
      hlsLoad = new Promise((resolve, reject) => {
        const script = document.createElement('script');
        script.src = 'https://cdn.jsdelivr.net/npm/hls.js@1.5.20/dist/hls.min.js';
        script.onload = () => window.Hls ? resolve(window.Hls) : reject(new Error('Không tải được hls.js.'));
        script.onerror = () => reject(new Error('Không tải được hls.js.'));
        document.head.appendChild(script);
      }).catch(error => { hlsLoad = null; throw error; });
    }
    return hlsLoad;
  }

  function clearPlayers() {
    for (const mode of ['hw', 'sw']) {
      if (players[mode]) { players[mode].destroy(); delete players[mode]; }
      const video = el('stream-' + mode);
      video.pause();
      video.removeAttribute('src');
      video.load();
      el('stream-' + mode + '-info').textContent = 'Chưa phát';
    }
    sessionKey = null;
  }

  async function attach(mode, url, key) {
    const video = el('stream-' + mode), info = el('stream-' + mode + '-info');
    if (video.canPlayType('application/vnd.apple.mpegurl')) {
      video.src = url;
      video.play().catch(() => {});
      info.textContent = 'HLS';
      return;
    }
    try {
      const Hls = await loadHls();
      if (!visible || sessionKey !== key) return;
      if (!Hls.isSupported()) throw new Error('Trình duyệt chưa hỗ trợ HLS.');
      const player = players[mode] = new Hls();
      player.loadSource(url);
      player.attachMedia(video);
      player.on(Hls.Events.MANIFEST_PARSED, () => video.play().catch(() => {}));
      player.on(Hls.Events.ERROR, (_, data) => {
        if (data.fatal) info.textContent = 'Lỗi phát HLS · ' + data.details;
      });
      info.textContent = 'HLS';
    } catch (error) {
      if (sessionKey === key) info.textContent = error.message;
    }
  }

  async function request(path, body) {
    const res = await fetch('/api/streams/' + path, {
      method: path === 'status' ? 'GET' : 'POST',
      headers: body ? {'Content-Type': 'application/json'} : {},
      body: body ? JSON.stringify(body) : undefined
    });
    const data = await res.json();
    if (!res.ok) throw new Error(typeof data.detail === 'string' ? data.detail : res.statusText);
    return data;
  }

  function render(state) {
    el('stream-start').disabled = state.running;
    el('stream-stop').disabled = !state.running;
    el('stream-mode').disabled = el('stream-res').disabled = el('stream-br').disabled = state.running;
    if (state.running && state.mode) el('stream-mode').value = state.mode;
    el('stream-message').textContent = state.error || (state.ready ? 'Đang streaming'
      : state.running ? 'Đang chờ FFmpeg tạo HLS…' : 'Luồng đã dừng.');
    const stats = state.stats || {};
    el('stream-stats').textContent = state.running
      ? 'Đầu ra đầu tiên · FPS ' + (stats.fps || '–') + ' · Frame ' + (stats.frame || '–')
        + ' · Speed ' + (stats.speed || '–')
        + (state.power_w == null ? '' : ' · Công suất ước lượng cả board ' + state.power_w.toFixed(2) + ' W') : '';
    const key = state.session_id;
    if (!state.running && sessionKey) clearPlayers();
    if (state.ready && sessionKey !== key) {
      clearPlayers();
      sessionKey = key;
      for (const mode of ['hw', 'sw']) {
        const url = (state.playlists || {})[mode];
        if (url) attach(mode, url, key);
        else el('stream-' + mode + '-info').textContent = 'Không chạy';
      }
    }
    for (const mode of ['hw', 'sw']) {
      el('stream-' + mode + '-card').hidden = state.running && state.mode !== 'both' && state.mode !== mode;
    }
  }

  async function poll(version) {
    if (!visible || version !== generation) return;
    if (!busy) {
      try {
        const state = await request('status');
        if (visible && version === generation && !busy) render(state);
      } catch (error) {
        if (visible && version === generation) el('stream-message').textContent = 'Lỗi API · ' + error.message;
      }
    }
    if (visible && version === generation) setTimeout(() => poll(version), 1500);
  }

  async function control(action) {
    if (busy) return;
    busy = true;
    el('stream-start').disabled = el('stream-stop').disabled = true;
    try {
      const state = await request(action, action === 'start' ? {mode: el('stream-mode').value, height: +el('stream-res').value, bitrate_k: +el('stream-br').value} : undefined);
      if (visible) render(state);
    } catch (error) {
      el('stream-message').textContent = error.message;
    } finally {
      busy = false;
    }
  }
  el('stream-start').onclick = () => control('start');
  el('stream-stop').onclick = () => control('stop');

  function navigate() {
    const streaming = location.hash === '#stream';
    el('dashboard-view').hidden = streaming;
    el('stream-view').hidden = !streaming;
    for (const [id, active] of [['nav-dashboard', !streaming], ['nav-stream', streaming]]) {
      if (active) el(id).setAttribute('aria-current', 'page');
      else el(id).removeAttribute('aria-current');
    }
    if (visible === streaming) return;
    visible = streaming;
    generation++;
    if (visible) poll(generation);
    else clearPlayers();
  }
  window.addEventListener('hashchange', navigate);
  navigate();
})();
