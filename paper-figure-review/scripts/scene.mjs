// Static, editable SVG. Units on the page are mm. No DOM or package imports.
// Projection and ordering adapted from schematic-figure and Diorama.
// See THIRD_PARTY_NOTICES.md for the source revisions and MIT terms.
const fmt = x => {
  if (!Number.isFinite(x)) throw new RangeError('Non-finite coordinate');
  return +x.toFixed(5);
};
const esc = s => String(s).replaceAll('&', '&amp;').replaceAll('<', '&lt;')
  .replaceAll('>', '&gt;').replaceAll('"', '&quot;');
const dot = (a,b) => a.reduce((sum,x,i) => sum + x*b[i], 0);
const sub = (a,b) => a.map((x,i) => x-b[i]);
const mid = (a,b) => a.map((x,i) => (x+b[i])/2);
const vec = v => {
  if (!Array.isArray(v) || v.length !== 3 || !v.every(Number.isFinite))
    throw new RangeError('Expected three finite coordinates');
  return v;
};

// +z up. Azimuth is measured from -y toward +x. The camera looks at target.
// With a finite distance (world units), scale is measured at target.
export function camera({origin=[0,0], target=[0,0,0], scale=1,
                        azimuth=24, elevation=26, distance=Infinity}={}) {
  if (!Array.isArray(origin) || origin.length!==2 || !Number.isFinite(origin[0]) ||
      !Number.isFinite(origin[1])) throw new RangeError('Expected two finite origin coordinates');
  if (![azimuth,elevation,scale].every(Number.isFinite) || scale<=0 || Math.abs(elevation)>=90 ||
      typeof distance!=='number' || !(distance>0)) throw new RangeError('Invalid camera parameters');
  vec(target);
  const a=azimuth*Math.PI/180, e=elevation*Math.PI/180;
  const c=Math.cos(a), s=Math.sin(a), f=Math.cos(e), t=Math.sin(e);
  const right=[c,s,0], down=[s*t,-c*t,-f], view=[s*f,-c*f,t];
  const depth = p => dot(sub(vec(p), target), view);
  function project(p) {
    const d=depth(p), r=sub(p,target);
    if (d>=distance) throw new RangeError('Point at or behind the camera');
    const k=scale/(1-d/distance);
    return [fmt(origin[0]+dot(right,r)*k),fmt(origin[1]+dot(down,r)*k)];
  }
  // For perspective, the direction to the observer depends on the point.
  const sight = p => view.map((v,i) => v-(p[i]-target[i])/distance);
  return {project, depth, sight, right, down, view};
}

export function group(id, ...parts) {
  const content=parts.flat(Infinity).join('');
  return content ? '<g id="'+esc(id)+'">'+content+'</g>' : '';
}

export function svg(width,height,...parts) {
  if (!(width>0 && height>0)) throw new RangeError('Expected positive page dimensions');
  const size=fmt(width)+'mm" height="'+fmt(height)+'mm" viewBox="0 0 '+fmt(width)+' '+fmt(height);
  return '<svg xmlns="http://www.w3.org/2000/svg" width="'+size+'">\n'+
    parts.flat(Infinity).join('\n')+'\n</svg>\n';
}

function pointSize(pt) {
  if (!Number.isFinite(pt) || pt<=0) throw new RangeError('Expected a positive size in points');
  return fmt(pt*25.4/72);
}

export function label(x,y,text,{id,pt=7,font='Arial',anchor='middle',bold=false,ink='#182d40'}={}) {
  const attr=id==null?'':' id="'+esc(id)+'"';
  return '<text'+attr+' x="'+fmt(x)+'" y="'+fmt(y)+'" text-anchor="'+esc(anchor)+
    '" font-family="'+esc(font)+'" font-size="'+pointSize(pt)+'" fill="'+esc(ink)+
    (bold?'" font-weight="bold':'')+'">'+esc(text)+'</text>';
}

// Multiple rings share a single editable path. Useful for a whole facade.
// Coordinates must already be projected; holes use the even-odd rule.
export function path(rings,fill,{stroke,pt=1,closed=true}={}) {
  const d=rings.filter(r=>r.length>=(closed?3:2)).map(r=>'M'+
    r.map(([x,y])=>fmt(x)+','+fmt(y)).join('L')+(closed?'Z':'')).join('');
  if (!d) return '';
  const line=stroke?' stroke="'+esc(stroke)+'" stroke-width="'+pointSize(pt)+
    '" stroke-linejoin="round" stroke-linecap="round"':'';
  return '<path d="'+d+'" fill="'+esc(fill??'none')+'" fill-rule="evenodd"'+line+'/>';
}

function corners(lo,hi) {
  vec(lo); vec(hi);
  if (lo.some((v,i)=>v>=hi[i])) throw new RangeError('Expected increasing box bounds');
  return Array.from({length:8},(_,mask)=>lo.map((v,i)=>mask&(1<<i)?hi[i]:v));
}

// Paint only visible faces. windows is [columns, rows] or unset.
// Each band lies on its facade even in perspective. Never copy a 2-D window grid.
export function box(cam,lo,hi,{colors=['#7897aa','#acc2cd','#e3ecee'],
                               windows,glass='#607e94'}={}) {
  const vertices=corners(lo,hi), parts=[];
  for (const axis of [1,0,2]) {
    const bit=1<<axis, sign=cam.sight(hi)[axis]>1e-10 ? 1 :
      cam.sight(lo)[axis]<-1e-10 ? -1 : 0;
    if (!sign) continue;
    const start=sign===1?bit:0, u=axis===0?2:1, v=axis===2?2:4;
    const face=[start,start+u,start+u+v,start+v].map(i=>vertices[i]);
    parts.push(path([face.map(cam.project)],colors[axis]));
    if (axis===2 || !windows) continue;
    const [cols,rows]=windows, pane=[];
    if (![cols,rows].every(n=>Number.isInteger(n)&&n>=0)) throw new RangeError('Invalid window grid');
    const point=(a,b)=>cam.project(face[0].map((x,i)=>
      x+a*(face[1][i]-x)+b*(face[3][i]-x)));
    for(let j=0;j<rows;j++) for(let i=0;i<cols;i++) {
      const x=(i+.16)/cols, y=(j+.30)/rows, w=.68/cols, h=.42/rows;
      pane.push([point(x,y),point(x+w,y),point(x+w,y+h),point(x,y+h)]);
    }
    parts.push(path(pane,glass));
  }
  return parts.join('');
}

// Ground-plane shadow cast by a box on z=floor, in the same world axes.
// Draw before the caster; for a roof, restrict the shadow to the supporting face.
export function shadow(cam,lo,hi,{sun=[-1,-.6,2],floor=lo[2],fill='#cad8de'}={}) {
  if (vec(sun)[2]<=0 || floor>lo[2]) throw new RangeError('Invalid sun or support plane');
  const pts=corners(lo,hi).map(([x,y,z])=>{
    const k=(z-floor)/sun[2];
    return cam.project([x-k*sun[0],y-k*sun[1],floor]);
  }).sort(([x,y],[u,v])=>x-u||y-v);
  function half(points) {
    const h=[];
    for (const p of points) {
      while (h.length>=2) {
        const a=h.at(-2), b=h.at(-1);
        if ((b[0]-a[0])*(p[1]-a[1])>(b[1]-a[1])*(p[0]-a[0])) break;
        h.pop();
      }
      h.push(p);
    }
    return h.slice(0,-1);
  }
  return path([[...half(pts),...half(pts.reverse())]],fill);
}

// Order whole disjoint objects. Intersecting geometry (e.g. a line passing
// behind a post) must first be split at its occlusion boundaries by the author.
export function ordered(cam,objects) {
  const items=objects.map(obj=>{
    const {lo,hi}=obj, pts=corners(lo,hi).map(cam.project);
    const range=i=>[Math.min(...pts.map(p=>p[i])),Math.max(...pts.map(p=>p[i]))];
    return {obj,x:range(0),y:range(1),depth:cam.depth(mid(lo,hi)),before:[]};
  }).sort((a,b)=>a.depth-b.depth);
  const overlap=(a,b)=>a[1]>b[0]&&b[1]>a[0];
  for (let j=1;j<items.length;j++) for (const a of items.slice(0,j)) {
    const b=items[j];
    if (!overlap(a.x,b.x)||!overlap(a.y,b.y)) continue;
    // Draw the far object first if a separating plane is visible edge-on
    // or obliquely. The eye may be between the two objects in perspective.
    for (let i=0;i<3;i++) {
      const [l,r]=a.obj.lo[i]<b.obj.lo[i]?[a,b]:[b,a];
      if (l.obj.hi[i]>r.obj.lo[i]) continue;
      if (cam.sight(r.obj.lo)[i]>0) r.before.push(l);
      else if (cam.sight(l.obj.hi)[i]<0) l.before.push(r);
      break;
    }
  }
  const result=[], seen=new Set();
  function visit(it) {
    if (seen.has(it)) return; // centre-depth order breaks cycles
    seen.add(it);
    it.before.forEach(visit);
    result.push(it.obj);
  }
  items.forEach(visit);
  return result;
}
