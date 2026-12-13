// CloudJobs v1. Private, data-only queue. No eval, external calls or file deletion.
const DEMO='{"project":"general-demo","schema":1,"shards":[{"op":"stats","values":[2,4,6]},{"op":"text","text":"hello cloud"},{"op":"sha256","text":"abc"}],"version":"1"}'
function install(){
  locked_(()=>{
    const w=workspace_(true)
    const key=sha_(DEMO)
    const p=project_(w,'general-demo')
    if(!find_(p.outputs,key+'.result.json')){
      if(!next_(w.inbox)) w.inbox.createFile(key+'.job.json',DEMO,'application/json')
      if(next_(w.inbox).getName()!==key+'.job.json')throw Error('Check inbox before first installation')
      process_(w,1)
      process_(w,8)
    }
    verify_(p,key)
    if(!timers_().length)ScriptApp.newTrigger('tick').timeBased().everyMinutes(15).create()
    console.log('READY '+timers_().length+' · '+w.root.getUrl()+' · inbox '+w.inbox.getUrl())
    console.log('Projects '+w.projects.getUrl()+' · sample '+p.outputs.getUrl())
  })
}
function tick(){locked_(()=>process_(workspace_(false),8))}
function pause(){locked_(()=>{for(const t of timers_())ScriptApp.deleteTrigger(t)})}
function audit(){locked_(()=>{
  const w=workspace_(false),p=project_(w,'general-demo')
  verify_(p,sha_(DEMO))
  console.log('timers='+timers_().length+' · '+read_(find_(w.root,'status.json')))
})}
function timers_(){return ScriptApp.getProjectTriggers().filter(t=>t.getHandlerFunction()==='tick'&&t.getEventType()===ScriptApp.EventType.CLOCK)}
function locked_(fn){
  const lock=LockService.getScriptLock()
  if(!lock.tryLock(2000))return
  try{fn()}finally{lock.releaseLock()}
}
function unique_(it){
  if(!it.hasNext())return null
  const item=it.next()
  if(it.hasNext())throw Error('Ambiguous name, check the workspace')
  return item
}
function private_(item){
  if(item.isTrashed()||item.getSharingAccess()!==DriveApp.Access.PRIVATE||item.getEditors().length||item.getViewers().length)throw Error('Private items only')
  return item
}
function folder_(dir,name,create=true){
  const f=unique_(dir.getFoldersByName(name))||(create && dir.createFolder(name))
  if(!f)throw Error('Missing folder '+name)
  return private_(f)
}
function workspace_(create){
  const props=PropertiesService.getScriptProperties()
  let id=props.getProperty('ROOT')
  if(!id){
    if(!create||DriveApp.getRootFolder().getFoldersByName('CloudJobs').hasNext())throw Error('Missing binding or existing workspace')
    id=DriveApp.createFolder('CloudJobs').getId()
    props.setProperty('ROOT',id)
  }
  const root=private_(DriveApp.getFolderById(id))
  if(root.getName()!=='CloudJobs')throw Error('Check workspace name')
  const w={root,inbox:folder_(root,'inbox',create),projects:folder_(root,'projects',create),failed:folder_(root,'failed',create)}
  if(create&&!find_(root,'使用说明.txt'))root.createFile('使用说明.txt',[
    'CloudJobs · 私有任务队列',
    '将按协议生成的 <SHA256>.job.json 放入 inbox。文件名摘要取自上传的原始 UTF-8 字节。仅接受 stats、text、sha256，单文件上限 2 MB，最多 256 片。',
    '每约 15 分钟检查一次。任务以 project 分区，通常每次最多处理 8 片。同一文件重复提交时复用结果。不要修改任务、断点和结果。',
    'projects/项目名/outputs 保存结果，done 存输入，checkpoints 存进度。failed 存不合规输入和错误说明。根目录 status.json 显示最近一次检查。',
    '自定义 Python 使用独立的本机或远程执行入口。这里不执行上传的脚本，不启动 GPU。请勿共享此工作区。运行 pause 暂停，install 恢复，tick 手动调度，audit 核验。'
  ].join('\n'))
  return w
}
function project_(w,name){
  if(typeof name!=='string'||!/^[a-z][a-z0-9-]{0,47}$/.test(name))throw Error('Invalid project')
  const dir=folder_(w.projects,name)
  return {dir,checkpoints:folder_(dir,'checkpoints'),outputs:folder_(dir,'outputs'),done:folder_(dir,'done')}
}
function sha_(s){
  return Utilities.computeDigest(Utilities.DigestAlgorithm.SHA_256,s,Utilities.Charset.UTF_8)
    .map(x=>('0'+(x&255).toString(16)).slice(-2)).join('')
}
function find_(dir,name){return unique_(dir.getFilesByName(name))}
function read_(f){return f.getBlob().getDataAsString('UTF-8')}
function put_(dir,name,value,immutable=false){
  const f=find_(dir,name),s=JSON.stringify(value)
  if(!f)return dir.createFile(name,s,'application/json')
  private_(f)
  if(f.getMimeType()!=='application/json')throw Error('Unexpected output format')
  if(immutable){
    if(read_(f)!==s)throw Error('Result conflict')
    return f
  }
  return f.setContent(s)
}
function next_(dir){
  const it=dir.getFiles()
  while(it.hasNext()){
    const f=it.next()
    if(f.getName().endsWith('.job.json'))return f
  }
  return null
}
function require_(ok){if(!ok)throw Error('Bad request')}
function calculate_(s){
  require_(s&&typeof s==='object'&&Object.keys(s).length===2)
  if(s.op==='stats'){
    const a=s.values
    require_(Array.isArray(a)&&a.length&&a.length<=10000&&a.every(x=>Number.isFinite(x)&&Math.abs(x)<=Number.MAX_SAFE_INTEGER))
    let total=0,c=0
    for(const v of a){
      const t=total+v
      c+=Math.abs(total)>=Math.abs(v)?(total-t)+v:(v-t)+total
      total=t
    }
    return {count:a.length,minimum:Math.min(...a),maximum:Math.max(...a),mean:(total+c)/a.length}
  }
  require_(typeof s.text==='string')
  if(s.op==='sha256')return {sha256:sha_(s.text)}
  require_(s.op==='text')
  return {characters:Array.from(s.text).length,bytes:Utilities.newBlob(s.text).getBytes().length,lines:s.text?s.text.split('\n').length:0}
}
function process_(w,limit){
  const status=(state,info={})=>{
    const row={utc:new Date().toISOString(),state,...info}
    put_(w.root,'status.json',row)
    console.log(JSON.stringify(row))
  }
  const f=next_(w.inbox)
  if(!f){status('idle');return}
  private_(f)
  let job,key,p,record,results
  try{
    require_(f.getSize()<=2000000&&f.getMimeType()!=='application/vnd.google-apps.shortcut')
    const raw=read_(f)
    key=sha_(raw)
    require_(f.getName()===key+'.job.json')
    try{job=JSON.parse(raw)}catch(_){throw Error("Bad request")}
    require_(job&&job.schema===1&&Object.keys(job).length===4&&typeof job.version==='string'&&job.version.trim()&&Utilities.newBlob(job.version).getBytes().length<=100)
    require_(typeof job.project==='string'&&/^[a-z][a-z0-9-]{0,47}$/.test(job.project))
    require_(Array.isArray(job.shards)&&job.shards.length&&job.shards.length<=256)
    p=project_(w,job.project)
    const cp=find_(p.checkpoints,key+'.json')
    record=cp?JSON.parse(read_(cp)):{schema:1,id:key,project:job.project,results:[]}
    results=record.results
    if(record.id!==key||record.project!==job.project||!Array.isArray(results)||results.length>job.shards.length)throw Error('Invalid checkpoint')
    const stop=Math.min(results.length+limit,job.shards.length)
    while(results.length<stop)results.push(calculate_(job.shards[results.length]))
  }catch(e){
    if(e.message!=='Bad request')throw e
    put_(w.failed,f.getId()+'.error.json',{error:'Invalid JSON, digest, protocol or shard',file:f.getId()})
    f.moveTo(w.failed)
    status('invalid',{file:f.getId()})
    return
  }
  const info={project:job.project,id:key,completed:results.length,total:job.shards.length}
  put_(p.checkpoints,key+'.json',record)
  if(info.completed!==info.total){status('running',info);return}
  const name=key+'.result.json', exists=find_(p.outputs,name)
  const output=put_(p.outputs,name,record,true)
  if(read_(output)!==JSON.stringify(record))throw Error('Read-back failed')
  f.moveTo(p.done)
  status(exists?'duplicate':'complete',{...info,url:output.getUrl()})
}
function verify_(p,key){
  const file=find_(p.outputs,key+'.result.json'), x=JSON.parse(read_(file))
  if(x.id!==key||x.results.length!==3||x.results[0].mean!==4||x.results[1].characters!==11||x.results[2].sha256!==sha_('abc'))throw Error('Test failed')
  console.log('PASS '+file.getUrl()+' '+JSON.stringify(x))
}
