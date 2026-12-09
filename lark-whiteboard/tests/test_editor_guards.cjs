// Fault boundary tests use a synthetic native app, never substitute for live evidence.
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const production=fs.readFileSync(path.join(__dirname,'../scripts/editor.js'),'utf8');
// Explicitly bypass only the production build pin in this synthetic fixture.
const buildGuard="if (!['15acf339','73a62bde'].includes(signature))";
const saveContractGuard="if(failed.length)return{available:false,reason:'UNVERIFIED_NATIVE_SAVE_INTERFACE',signature:saveSignature,failed};";
assert.ok(production.includes(buildGuard));assert.ok(production.includes(saveContractGuard));
const source=production.replace(buildGuard,'if (false)');
let contentCalls=0,selected=[];
const shape=(id,locked=false)=>({id,type:13,page:{info:{locked,baseV2:{x:0,y:0,width:100,height:60},compositeShape:{shapeType:11},textV2:{text:id,fontSize:18}}}});
const a=shape('a'),b=shape('b',true),group={id:'g',children:[a,b],page:{info:{baseV2:{x:0,y:0,width:200,height:60}}}};
a.parent=group;b.parent=group;
const line={id:'c',type:15,attachProps:{start:{id:'b',position:{x:1,y:.5}},end:{id:'a',position:{x:0,y:.5}}},lineProps:{lineType:0,points:[{x:100,y:30},{x:200,y:30}]},toGlobalPoint:p=>p,page:{info:{baseV2:{x:100,y:30,width:100,height:0},connectorV2:{shape:0}}}};
const app={docState:{whiteboardToken:'BoardTest',docxToken:'DocTest',seq:0,savedSeq:0,permission:{canEdit:true}},isResourceLoaded:true,
  nodeManager:{nodeMap:new Map([a,b,group,line].map(n=>[n.id,n]))},api:{graphicNodeToPageNode:n=>n.page,getSelectNodes:()=>selected},
  commandManager:{handlers:new Map(['Select','Move','TextFontSize'].map(k=>[k,{execute(){}}])),execute(name,args){if(name==='Select'){selected=args.nodeIds.map(id=>app.nodeManager.nodeMap.get(id));return;}contentCalls++;throw new Error('CONTENT_CALL_FAILED');}},
  actionManager:{execAction(){}},undoRedoManager:{undoStack:[]}};
app.actionManager.ioManager={inited:true,pendingActions:[],docState:{appliedVersion:2},
  sendAction(e){if(!this.inited){this.pendingActions.push(e);return;}TZ(this.docState.whiteboardToken,e),this.channelManager.sendAction(e);},
  sendPendingActions(){this.pendingActions.forEach(e=>this.channelManager.sendAction(e));this.pendingActions=[];},
  channelManager:{orderChannel:{localActions:[],localProcessing:false,localOffline:false,
    getBaseSeq(){return this.docState.appliedVersion;},
    addLocalAction(e){this.localActions.push(e);this.processLocalActions();},
    flushLocalActions(){if(!this.localActions.length||this.localOffline)return;if(se(e))return;this.sendLocalAction(this.localActions[0]);this.rebaseSeq({});}}}};
app.plugins=[{saveState:'saved',httpSavingSet:new Set(),
  hasUncommitData(){return 'saving'===this.saveState;},
  updateSaveState(){this.saveState='saved'===this.webScoketSaveState&&'saved'===this.httpSaveState?'saved':'saving';}}];
let entered=true,entryCalls=0;
const element={closest:()=>entered?{}:null,__reactFiberTest:{memoizedProps:{app,onDoubleClick:()=>entryCalls++},return:null}};
const ctx={URL,Map,Set,location:{origin:'https://test.feishu.cn',pathname:'/docx/DocTest'},document:{querySelectorAll:()=>[element]}};
const adapter=vm.runInNewContext('('+source+')',ctx),req={document_url:'https://test.feishu.cn/docx/DocTest',docx_token:'DocTest',whiteboard_token:'BoardTest'};
const run=op=>adapter({...req,expected:adapter({...req,operation:{kind:'inspect'}}).nodes,operation:op});
for(const [key,value,pattern] of [['canEdit',false,/EDITOR_PERMISSION_DENIED/],['canEdit',undefined,/EDITOR_PERMISSION_UNAVAILABLE/],
                                ['isResourceLoaded',false,/EDITOR_RESOURCES_NOT_LOADED/],['isResourceLoaded',undefined,/EDITOR_RESOURCES_NOT_LOADED/]]){
  const target=key==='canEdit'?app.docState.permission:app,original=target[key];target[key]=value;
  assert.equal(adapter({...req,operation:{kind:'inspect'}}).nodes.length,4);
  const blocked=run({kind:'move',ids:['a'],dx:1,dy:0});
  assert.match(blocked.adapter_error,pattern);assert.equal(blocked.content_write_started,false);
  target[key]=original;
}
entered=false;
const notEntered=run({kind:'move',ids:['a'],dx:1,dy:0});
assert.match(notEntered.adapter_error,/EDITOR_NOT_ENTERED/);assert.equal(notEntered.content_write_started,false);
const noOpEntry=run({kind:'enter'});
assert.equal(noOpEntry.entered,false);assert.equal(noOpEntry.entry_invoked,true);assert.equal(entryCalls,1);
for(const value of [false,undefined]){
  app.docState.permission.canEdit=value;
  const previewEntry=run({kind:'enter'});
  assert.equal(previewEntry.entry_invoked,true);assert.equal(previewEntry.content_write_started,false);
  assert.match(run({kind:'move',ids:['a'],dx:1,dy:0}).adapter_error,/EDITOR_PERMISSION_/);
}
app.docState.permission.canEdit=true;
entered=true;
assert.equal(run({kind:'enter'}).entry_invoked,false);assert.equal(entryCalls,3);assert.equal(contentCalls,0);
console.log('PASS: permission, resources and actual entry block content; no-op entry stays observable');
a.getLineAttachPoint=()=>({x:200,y:30});b.getLineAttachPoint=()=>({x:200,y:30});
let geometry=adapter({...req,operation:{kind:'inspect'}}).binding_geometry.find(v=>v.id==='c');
assert.equal(geometry.valid,false);assert.equal(geometry.start.actual.x,100);assert.equal(geometry.start.expected.x,200);
b.getLineAttachPoint=()=>({x:100,y:30});
geometry=adapter({...req,operation:{kind:'inspect'}}).binding_geometry.find(v=>v.id==='c');
assert.equal(geometry.valid,true);assert.equal(geometry.start.valid,true);assert.equal(contentCalls,0);
assert.match(run({kind:'move',ids:['g'],dx:10,dy:0}).adapter_error,/LOCKED_OBJECT/);
assert.match(run({kind:'anchors',id:'c',start:{snap_to:'right',position:{x:1,y:.5}}}).adapter_error,/LOCKED_OBJECT/);
assert.equal(contentCalls,0);
assert.match(run({kind:'move',ids:['g','a'],dx:10,dy:0}).adapter_error,/LOCKED_OBJECT/);
b.page.info.locked=false;
const guardFree=shape('unknown-text-build');app.nodeManager.nodeMap.set(guardFree.id,guardFree);
const independentTextGuard=shape('independent-text-guard');independentTextGuard.type=3;
app.nodeManager.nodeMap.set(independentTextGuard.id,independentTextGuard);
independentTextGuard.parent=group;
const selectedBeforeEmpty=[...selected];
const emptyTextGuard=run({kind:'text',id:independentTextGuard.id,text:''});
assert.match(emptyTextGuard.adapter_error,/INDEPENDENT_TEXT_CLEAR_NOT_VERIFIED/);
assert.equal(emptyTextGuard.content_write_started,false);assert.equal(contentCalls,0);
assert.deepEqual(selected,selectedBeforeEmpty);
independentTextGuard.parent=undefined;
const textGuard=run({kind:'text',id:guardFree.id,text:'changed'});
assert.match(textGuard.adapter_error,/UNVERIFIED_TEXT_EDITOR_BUILD/);
assert.equal(textGuard.content_write_started,false);assert.equal(contentCalls,0);
const unknownCaptionLine={...line,id:'unknown-caption-build',parent:undefined};app.nodeManager.nodeMap.set(unknownCaptionLine.id,unknownCaptionLine);
const captionGuard=run({kind:'caption',id:unknownCaptionLine.id,text:'changed'});
assert.match(captionGuard.adapter_error,/UNVERIFIED_TEXT_EDITOR_BUILD/);
assert.equal(captionGuard.content_write_started,false);assert.equal(contentCalls,0);
assert.match(run({kind:'move',ids:['g','a'],dx:10,dy:0}).adapter_error,/SELECTION_OVERLAP/);
app.api.getSelectNodes=()=>[];
app.nodeManager.nodeMap.set('free',shape('free'));
const selection=run({kind:'font',id:'free',font_size:22});
assert.match(selection.adapter_error,/NATIVE_SELECTION_MISMATCH/);assert.equal(selection.content_write_started,false);assert.equal(contentCalls,0);
app.api.getSelectNodes=()=>selected;
const failure=run({kind:'font',id:'free',font_size:22});
assert.match(failure.adapter_error,/CONTENT_CALL_FAILED/);assert.equal(failure.content_write_started,true);assert.equal(contentCalls,1);
console.log('PASS: synthetic locks, selection and content-start receipts');

const io=app.actionManager.ioManager,channel=io.channelManager.orderChannel;
channel.localActions.push({});
const waiting=run({kind:'font',id:'free',font_size:22});
assert.match(waiting.adapter_error,/UNSAVED_NATIVE_IO_STATE/);
assert.equal(waiting.content_write_started,false);assert.equal(contentCalls,1);
channel.localActions=[];
io.inited=1;
const invalidSave=run({kind:'font',id:'free',font_size:22});
assert.match(invalidSave.adapter_error,/NATIVE_SAVE_STATE_INVALID/);
assert.equal(invalidSave.content_write_started,false);assert.equal(contentCalls,1);
io.inited=true;
app.commandManager.execute=(name,args)=>{
  if(name==='Select'){selected=args.nodeIds.map(id=>app.nodeManager.nodeMap.get(id));return;}
  contentCalls++;
  app.nodeManager.nodeMap.get('free').page.info.textV2.fontSize=args.fontSize;
  channel.localActions.push({});
};
const unchanged=run({kind:'font',id:'free',font_size:18});
assert.equal(unchanged.save_fence.before_applied_version,2);
assert.equal(unchanged.save_fence.requires_ack,false);
assert.equal(unchanged.native_save.ordered_pending,1);
channel.localActions=[];
const changed=run({kind:'font',id:'free',font_size:22});
assert.equal(changed.save_fence.requires_ack,true);
assert.equal(changed.native_save.ordered_pending,1);
console.log('PASS: native pending queue blocks before content and save fences distinguish visible changes');

channel.localActions=[];
const originalCommand=app.commandManager.execute;
let guardContentCalls=0,guardSelections=0;
app.commandManager.handlers.set('Delete',{execute(){}});
app.commandManager.execute=(name,args)=>{
  if(name==='Select'){guardSelections++;selected=args.nodeIds.map(id=>app.nodeManager.nodeMap.get(id));return;}
  guardContentCalls++;throw new Error('GUARD_CONTENT_BOUNDARY');
};
const boundLine=(id,start,end)=>({id,type:15,attachProps:{start:{id:start.id,position:{x:1,y:.5}},end:{id:end.id,position:{x:0,y:.5}}},
  lineProps:{lineType:0,points:[{x:100,y:30},{x:200,y:30}]},toGlobalPoint:p=>p,
  page:{info:{baseV2:{x:100,y:30,width:100,height:0},connectorV2:{shape:0,
    startObject:{objectId:start.id,snapTo:2,position:{x:1,y:.5}},endObject:{objectId:end.id,snapTo:4,position:{x:0,y:.5}}}}}});
const guardLeft=shape('guard-left'),guardRight=shape('guard-right'),guardLine=boundLine('guard-line',guardLeft,guardRight);
for(const n of [guardLeft,guardRight,guardLine])app.nodeManager.nodeMap.set(n.id,n);
for(const op of [{kind:'reconnect',id:guardLine.id,end_id:guardLeft.id},
                {kind:'reconnect',id:guardLine.id,start_id:guardRight.id},
                {kind:'reconnect',id:guardLine.id,start_id:guardLeft.id,end_id:guardLeft.id}]){
  // Native shape projection retains the type used by the append validator.
for (const [nativeType, name] of [[2,'ellipse'],[5,'parallelogram'],[8,'round_rect'],[10,'diamond'],[11,'rect']]) {
  app.nodeManager.nodeMap.set('shape',{id:'shape',type:13,
    page:{info:{baseV2:{x:0,y:0,width:20,height:20},
      compositeShape:{shapeType:nativeType},textV2:{text:'module',fontSize:20},theme:{}}}});
  const inspected=adapter(req).nodes.find(n=>n.id==='shape');
  assert.equal(inspected.shape,name);
  app.nodeManager.nodeMap.delete('shape');
}const rejected=run(op);
  assert.match(rejected.adapter_error,/SELF_CONNECTION_NOT_VERIFIED/);
  assert.equal(rejected.content_write_started,false);
}
const sameEnds=run({kind:'reconnect',id:guardLine.id,start_id:guardLeft.id,end_id:guardRight.id});
assert.equal(sameEnds.adapter_error,undefined);assert.equal(sameEnds.content_write_started,false);
assert.equal(guardContentCalls,0);assert.equal(guardSelections,0);

const outside=shape('guard-outside'),spare=shape('guard-spare'),foreignLine=boundLine('guard-foreign-line',outside,spare);
const foreignGroup={id:'guard-group',children:[spare,foreignLine],page:{info:{baseV2:{x:0,y:0,width:200,height:60}}}};
spare.parent=foreignGroup;foreignLine.parent=foreignGroup;
for(const n of [outside,spare,foreignLine,foreignGroup])app.nodeManager.nodeMap.set(n.id,n);
for(const op of [{kind:'delete',ids:[outside.id],delete_ids:[outside.id,foreignLine.id]},
                {kind:'delete',ids:[foreignLine.id],delete_ids:[foreignLine.id]}]){
  // Native shape projection retains the type used by the append validator.
for (const [nativeType, name] of [[2,'ellipse'],[5,'parallelogram'],[8,'round_rect'],[10,'diamond'],[11,'rect']]) {
  app.nodeManager.nodeMap.set('shape',{id:'shape',type:13,
    page:{info:{baseV2:{x:0,y:0,width:20,height:20},
      compositeShape:{shapeType:nativeType},textV2:{text:'module',fontSize:20},theme:{}}}});
  const inspected=adapter(req).nodes.find(n=>n.id==='shape');
  assert.equal(inspected.shape,name);
  app.nodeManager.nodeMap.delete('shape');
}const rejected=run(op);
  assert.match(rejected.adapter_error,/GROUP_MEMBER_DELETE_NOT_VERIFIED/);
  assert.equal(rejected.content_write_started,false);
}
assert.equal(guardContentCalls,0);assert.equal(guardSelections,0);
const wholeGroup=run({kind:'delete',ids:[foreignGroup.id],delete_ids:[foreignGroup.id,spare.id,foreignLine.id]});
assert.match(wholeGroup.adapter_error,/GUARD_CONTENT_BOUNDARY/);
assert.equal(wholeGroup.content_write_started,true);assert.equal(guardContentCalls,1);assert.equal(guardSelections,1);
app.commandManager.execute=originalCommand;
console.log('PASS: merged reconnect endpoints and complete deletion membership reject before content; whole-group deletion remains allowed');

// Native Group omits a selected bound line if a bound module is outside the
// selection. These synthetic checks verify rejection before Select/content.
app.commandManager.handlers.set('Group',{execute(){}});
let groupSelections=0,groupContentCalls=0;
app.commandManager.execute=(name,args)=>{
  if(name==='Select'){groupSelections++;selected=args.nodeIds.map(id=>app.nodeManager.nodeMap.get(id));return;}
  groupContentCalls++;throw new Error('GROUP_CONTENT_BOUNDARY');
};
const groupThird=shape('group-third');
const groupFree=boundLine('group-free-line',guardLeft,guardRight);
groupFree.attachProps.start.id='';groupFree.attachProps.end.id='';
delete groupFree.page.info.connectorV2.startObject;delete groupFree.page.info.connectorV2.endObject;
const groupHalfStart=boundLine('group-half-start',guardLeft,guardRight),groupHalfEnd=boundLine('group-half-end',guardLeft,guardRight);
groupHalfStart.attachProps.end.id='';delete groupHalfStart.page.info.connectorV2.endObject;
groupHalfEnd.attachProps.start.id='';delete groupHalfEnd.page.info.connectorV2.startObject;
for(const n of [groupThird,groupFree,groupHalfStart,groupHalfEnd])app.nodeManager.nodeMap.set(n.id,n);
for(const ids of [[guardLeft.id,groupThird.id,guardLine.id],
                 [guardRight.id,groupThird.id,guardLine.id],
                 [groupThird.id,guardLine.id],[groupThird.id,groupHalfStart.id],[groupThird.id,groupHalfEnd.id]]){
  // Native shape projection retains the type used by the append validator.
for (const [nativeType, name] of [[2,'ellipse'],[5,'parallelogram'],[8,'round_rect'],[10,'diamond'],[11,'rect']]) {
  app.nodeManager.nodeMap.set('shape',{id:'shape',type:13,
    page:{info:{baseV2:{x:0,y:0,width:20,height:20},
      compositeShape:{shapeType:nativeType},textV2:{text:'module',fontSize:20},theme:{}}}});
  const inspected=adapter(req).nodes.find(n=>n.id==='shape');
  assert.equal(inspected.shape,name);
  app.nodeManager.nodeMap.delete('shape');
}const rejected=run({kind:'group',ids});
  assert.match(rejected.adapter_error,/GROUP_BOUND_ENDPOINT_OUTSIDE_SELECTION/);
  assert.equal(rejected.content_write_started,false);
}
assert.equal(groupSelections,0);assert.equal(groupContentCalls,0);
const groupMissingAttach=boundLine('group-missing-attach',guardLeft,guardRight);
delete groupMissingAttach.attachProps;app.nodeManager.nodeMap.set(groupMissingAttach.id,groupMissingAttach);
const absentAttach=run({kind:'group',ids:[guardLeft.id,guardRight.id,groupMissingAttach.id]});
assert.match(absentAttach.adapter_error,/GROUP_LINE_ATTACH_UNAVAILABLE/);
assert.equal(absentAttach.content_write_started,false);assert.equal(groupSelections,0);assert.equal(groupContentCalls,0);
for(const ids of [[guardLeft.id,guardRight.id,guardLine.id],[groupThird.id,groupFree.id],
                 [guardLeft.id,groupHalfStart.id],[guardRight.id,groupHalfEnd.id]]){
  const permitted=run({kind:'group',ids});
  assert.match(permitted.adapter_error,/GROUP_CONTENT_BOUNDARY/);
  assert.equal(permitted.content_write_started,true);
}
assert.equal(groupSelections,4);assert.equal(groupContentCalls,4);
app.commandManager.execute=originalCommand;
console.log('PASS: group endpoints outside selection reject before Select/content; complete bindings and free lines reach Group');

// A separate app isolates arrangement tests from the grouped/locked fixtures.
// Native selection order can differ from the requested ID order.
let arrangementSelected=[],arrangementCalls=0,observedOrder=[];
const arrangeShape=(id,x,y,width,height,angle=0)=>({
  id,type:13,outer:{minX:x,minY:y,maxX:x+width,maxY:y+height},
  getBounds(){return this.outer;},
  page:{info:{baseV2:{x:x+7,y:y+11,width:height,height:width,angle},
    compositeShape:{shapeType:11},textV2:{text:id,fontSize:18}}}
});
const arrangeA=arrangeShape('a',0,80,100,60),arrangeB=arrangeShape('b',150,30,40,100,90),
  arrangeC=arrangeShape('c',300,120,60,80,-30);
const arrangeApp={
  docState:{whiteboardToken:'BoardTest',docxToken:'DocTest',seq:0,savedSeq:0,permission:{canEdit:true}},isResourceLoaded:true,
  nodeManager:{nodeMap:new Map([arrangeA,arrangeB,arrangeC].map(n=>[n.id,n]))},
  api:{graphicNodeToPageNode:n=>n.page,getSelectNodes:()=>arrangementSelected},
  commandManager:{handlers:new Map([['Select',{execute(){}}],['Align',{
    alignTop(nodes){arrangementCalls++;observedOrder=nodes.map(n=>n.id);
      for(const n of nodes){const dy=30-n.outer.minY;n.outer.minY+=dy;n.outer.maxY+=dy;n.page.info.baseV2.y+=dy;}}
  }]]),
    execute(name,args){assert.equal(name,'Select');
      const lookup=arrangeApp.nodeManager.nodeMap;
      arrangementSelected=['c','a','b'].filter(id=>args.nodeIds.includes(id)).map(id=>lookup.get(id));}},
  actionManager:{execAction(){},ioManager:{inited:true,pendingActions:[],docState:{appliedVersion:2},
    sendAction(e){if(!this.inited){this.pendingActions.push(e);return;}this.channelManager.sendAction(e);},
    sendPendingActions(){this.pendingActions.forEach(e=>this.channelManager.sendAction(e));this.pendingActions=[];},
    channelManager:{orderChannel:{localActions:[],localProcessing:false,localOffline:false,
      getBaseSeq(){return this.docState.appliedVersion;},
      addLocalAction(e){this.localActions.push(e);this.processLocalActions();},
      flushLocalActions(){if(!this.localActions.length||this.localOffline)return;this.sendLocalAction(this.localActions[0]);this.rebaseSeq({});}}}}},
  undoRedoManager:{undoStack:[]},plugins:[{saveState:'saved',httpSavingSet:new Set(),
    hasUncommitData(){return 'saving'===this.saveState;},
    updateSaveState(){this.saveState='saved'===this.webScoketSaveState&&'saved'===this.httpSaveState?'saved':'saving';}}],
  interactCtx:{}
};
const arrangeElement={closest:()=>({}),__reactFiberTest:{memoizedProps:{app:arrangeApp},return:null}};
const arrangeContext={URL,Map,Set,location:{origin:'https://test.feishu.cn',pathname:'/docx/DocTest'},
  document:{querySelectorAll:()=>[arrangeElement]}};
const arrangeAdapter=vm.runInNewContext('('+source+')',arrangeContext);
const arrangeRequest={document_url:req.document_url,docx_token:req.docx_token,whiteboard_token:req.whiteboard_token};
const arrangeRun=operation=>arrangeAdapter({...arrangeRequest,
  expected:arrangeAdapter({...arrangeRequest,operation:{kind:'inspect'}}).nodes,operation});
const validBounds=arrangeB.getBounds;
for(const invalid of [undefined,()=>null,()=>({minX:150,minY:30,maxX:150,maxY:130}),
                     ()=>({minX:NaN,minY:30,maxX:190,maxY:130}),
                     ()=>({minX:150,minY:30,maxX:190,maxY:20})]){
  arrangeB.getBounds=invalid;
  // Native shape projection retains the type used by the append validator.
for (const [nativeType, name] of [[2,'ellipse'],[5,'parallelogram'],[8,'round_rect'],[10,'diamond'],[11,'rect']]) {
  app.nodeManager.nodeMap.set('shape',{id:'shape',type:13,
    page:{info:{baseV2:{x:0,y:0,width:20,height:20},
      compositeShape:{shapeType:nativeType},textV2:{text:'module',fontSize:20},theme:{}}}});
  const inspected=adapter(req).nodes.find(n=>n.id==='shape');
  assert.equal(inspected.shape,name);
  app.nodeManager.nodeMap.delete('shape');
}const rejected=arrangeRun({kind:'align_top',ids:['a','b','c']});
  assert.match(rejected.adapter_error,/ARRANGEMENT.*BOUNDS|BOUNDS.*ARRANGEMENT/);
  assert.equal(rejected.content_write_started,false);assert.equal(arrangementCalls,0);
}
arrangeB.getBounds=validBounds;
const aligned=arrangeRun({kind:'align_top',ids:['a','b','c']});
assert.equal(aligned.adapter_error,undefined);
assert.deepEqual(observedOrder,['c','a','b']);
assert.deepEqual(Array.from(aligned.arrangement_order),['c','a','b']);
assert.equal(aligned.content_write_started,true);assert.equal(arrangementCalls,1);
assert.equal(aligned.arrangement_bounds.a.y,30);assert.equal(aligned.arrangement_bounds.b.y,30);
assert.equal(aligned.arrangement_bounds.c.y,30);
assert.equal(arrangeB.page.info.baseV2.angle,90);
console.log('PASS: missing arrangement bounds reject before content; native selection order is reported unchanged');

// Native save semantic contract: minified helper renames and socket typo fix
// stay accepted while keeping the observed hash, whereas breaking any of the
// seven save-contract methods rejects before writing.
const saveBeforeInspect=adapter({...req,operation:{kind:'inspect'}}).native_save;
assert.equal(saveBeforeInspect.available,true);
assert.equal(saveBeforeInspect.contract,'io-order-channel-v1');
assert.match(saveBeforeInspect.signature,/^[0-9a-f]{1,8}$/);
const origSend=io.sendAction,origFlush=channel.flushLocalActions,origUpdate=app.plugins[0].updateSaveState;
io.sendAction=function sendAction(e){if(!this.inited){this.pendingActions.push(e);return;}AB(this.docState.whiteboardToken,e),this.channelManager.sendAction(e);};
channel.flushLocalActions=function flushLocalActions(){if(!this.localActions.length||this.localOffline)return;if(cd(e)&&ef(e))return;this.sendLocalAction(this.localActions[0]);this.rebaseSeq({});};
app.plugins[0].updateSaveState=function updateSaveState(){this.saveState='saved'===this.webSocketSaveState&&'saved'===this.httpSaveState?'saved':'saving';};
const renamedInspect=adapter({...req,operation:{kind:'inspect'}}).native_save;
assert.equal(renamedInspect.available,true);
assert.equal(renamedInspect.contract,'io-order-channel-v1');
assert.notEqual(renamedInspect.signature,saveBeforeInspect.signature);
assert.match(renamedInspect.signature,/^[0-9a-f]{1,8}$/);
io.sendAction=origSend;channel.flushLocalActions=origFlush;app.plugins[0].updateSaveState=origUpdate;

const contractMutations=[
  ['io.sendAction',io,'sendAction',function sendAction(e){this.channelManager.sendAction(e);}],
  ['io.sendPendingActions',io,'sendPendingActions',function sendPendingActions(){this.pendingActions=[];}],
  ['ch.getBaseSeq',channel,'getBaseSeq',function getBaseSeq(){return this.docState.seq;}],
  ['ch.addLocalAction',channel,'addLocalAction',function addLocalAction(e){this.localActions.push(e);}],
  ['ch.flushLocalActions',channel,'flushLocalActions',function flushLocalActions(){this.localActions=[];}],
  ['p.hasUncommitData',app.plugins[0],'hasUncommitData',function hasUncommitData(){return false;}],
  ['p.updateSaveState',app.plugins[0],'updateSaveState',function updateSaveState(){this.saveState='saved';}]
];
const callsBeforeContract=contentCalls;
for(const [label,target,prop,broken] of contractMutations){
  const savedFn=target[prop];
  target[prop]=broken;
  const inspectedSave=adapter({...req,operation:{kind:'inspect'}}).native_save;
  assert.equal(inspectedSave.available,false);
  assert.equal(inspectedSave.reason,'UNVERIFIED_NATIVE_SAVE_INTERFACE');
  assert.deepEqual(Array.from(inspectedSave.failed),[label]);
  const blockedWrite=run({kind:'font',id:'free',font_size:22});
  assert.match(blockedWrite.adapter_error,/UNVERIFIED_NATIVE_SAVE_INTERFACE/);
  assert.equal(blockedWrite.content_write_started,false);
  target[prop]=savedFn;
}
assert.equal(contentCalls,callsBeforeContract);
console.log('PASS: native save semantic contract tolerates minified renames and rejects broken save methods');

