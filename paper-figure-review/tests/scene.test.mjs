import test from 'node:test';
import assert from 'node:assert/strict';
import {camera, box, ordered, group, path, label, shadow, svg} from '../scripts/scene.mjs';

test('one camera for CAD and world geometry; perspective scales around target',()=>{
  const c=camera({origin:[8,9],target:[1,2,3]});
  assert.deepEqual(c.project([1,2,3]),[8,9]);
  assert.deepEqual(c.project(c.view.map((v,i)=>v+1+i)),[8,9]);
  assert.deepEqual(c.project(c.right.map((v,i)=>v+1+i)),[9,9]);
  const p=camera({azimuth:0,elevation:0,distance:20});
  assert.deepEqual(p.project([2,-10,3]),[4,-6]);
  assert.deepEqual(p.project([2,20,3]),[1,-1.5]);
  assert.throws(()=>p.project([1,-20,0]),RangeError);
  assert.throws(()=>p.project([1,NaN,0]),RangeError);
});

test('visible faces, one path per grid and shadows on the support plane',()=>{
  const cam=camera(), lo=[0,0,0], hi=[4,5,8];
  const building=box(cam,lo,hi,{windows:[4,3]});
  assert.equal(building.match(/<path /g).length,5);
  assert.equal(building.match(/M/g).length,27);
  assert.equal(box(camera({azimuth:0,elevation:0}),lo,hi).match(/<path /g).length,1);
  assert.match(shadow(cam,lo,hi),/Z"/);
  assert.throws(()=>shadow(cam,lo,hi,{floor:1}),RangeError);
  assert.throws(()=>box(cam,hi,lo),RangeError);
});

test('support painted before equipment, even if centre depths disagree',()=>{
  const roof={lo:[0,0,0],hi:[32,12,8]}, sensor={lo:[0,9,8],hi:[4,12,11]};
  const cam=camera({elevation:30});
  for(const objects of [[roof,sensor],[sensor,roof]])
    assert.deepEqual(ordered(cam,objects),[roof,sensor]);
  const west={lo:[-4,0,0],hi:[0,4,5]}, east={lo:[0,0,0],hi:[4,4,5]};
  for(const side of [-1,1]){
    const view=camera({azimuth:side*65});
    assert.equal(ordered(view,[west,east])[1],side>0?east:west);
  }
});

test('independent SVG groups, physical units, literal text, no empty geometry',()=>{
  const line=path([[[1,1],[4,5]]],null,{stroke:'#123456',closed:false});
  const doc=svg(80,30,group('unit',line),label(8,6,'A & <B>',{bold:true}));
  assert.match(doc,/width="80mm" height="30mm" viewBox="0 0 80 30"/);
  assert.match(doc,/<g id="unit"><path .*stroke-width="0.35278"/);
  assert.match(doc,/font-weight="bold">A &amp; &lt;B&gt;<\/text>/);
  assert.equal(group('empty',path([[]],'#fff')),'');
  assert.doesNotMatch(doc,/<image|<filter|<script/);
});

test('editable text IDs are optional and escaped; reject unusable geometry and sizes',()=>{
  assert.match(label(1,2,'Lab',{id:'A&B'}),/^<text id="A&amp;B" x="1"/);
  assert.match(label(1,2,'Lab'),/^<text x="1"/);
  for(const origin of [[0],[0,Infinity],null]) assert.throws(()=>camera({origin}),RangeError);
  assert.throws(()=>camera({azimuth:NaN}),RangeError);
  for(const pt of [0,-1,NaN,Infinity]){
    assert.throws(()=>label(1,2,'Lab',{pt}),RangeError);
    assert.throws(()=>path([[[0,0],[2,2]]],null,{stroke:'black',pt,closed:false}),RangeError);
  }
});
