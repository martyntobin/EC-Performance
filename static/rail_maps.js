/* Local reference data; only background image tiles leave the portal. */
function initialiseRailMaps(root) {
  'use strict';
  root = root || document;
  const mapElement = root.querySelector('[data-route-map]:not([data-map-bound])');
  const pickers = root.querySelectorAll('[data-location-picker]:not([data-map-bound])');
  if ((!mapElement && !pickers.length) || !window.L) return;
  const labels = {plan:'Plan',risk:'Risk',action:'Action',opportunity:'Problem statement',feedback:'Feedback'};
  const attribution = 'Rail data: Network Rail / GB Railway Data Ltd / Raileasy UK · <a href="/static/rail/SOURCES.md">Sources & licence</a>';
  let lines;
  function coordinates(lat,lon) { return Number.isFinite(lat) && Number.isFinite(lon) && lat>=49 && lat<=61.5 && lon>=-9 && lon<=3; }
  function node(tag,text,className) { const el=document.createElement(tag); if(text!==undefined) el.textContent=text; if(className) el.className=className; return el; }
  function notice(container,text) {
    let el=container.parentElement.querySelector('[data-map-notice]');
    if(!el) { el=node('p','', 'muted'); el.dataset.mapNotice=''; el.setAttribute('role','status'); container.after(el); }
    el.textContent=text;
  }
  function createMap(container) {
    const map=L.map(container,{preferCanvas:true,scrollWheelZoom:false,minZoom:5,maxZoom:18,maxBounds:[[49,-9],[61.5,3]],maxBoundsViscosity:0.8}).setView([54.2,-1.8],6);
    L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
      maxZoom:19,referrerPolicy:'strict-origin-when-cross-origin',
      attribution:'© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap contributors</a>'
    }).on('tileerror',()=>notice(container,'Background map unavailable. The local railway overlay and recorded pins are still available.')).addTo(map);
    map.attributionControl.addAttribution(attribution);
    if(!lines) lines=fetch('/static/rail/lines.geojson',{credentials:'same-origin'}).then(r=>{if(!r.ok)throw Error();return r.json();});
    lines.then(data=>L.geoJSON(data,{interactive:false,style:{color:'#344b59',weight:2,opacity:0.65}}).addTo(map))
      .catch(()=>notice(container,'The railway overlay could not be loaded. Recorded pins remain available; refresh to retry.'));
    L.control.scale({imperial:false}).addTo(map);
    return map;
  }
  function icon(kind,count=1) {
    return L.divIcon({className:'record-map-pin type-'+kind,html:node('span',String(count)),iconSize:[32,32],iconAnchor:[16,16]});
  }
  if(mapElement) {
    mapElement.dataset.mapBound = 'true';
    const records=JSON.parse(document.querySelector('[data-map-records]').dataset.mapRecords);
    const checks=[...document.querySelectorAll('[data-map-type]')];
    const map=createMap(mapElement), markers=L.featureGroup().addTo(map);
    let unmapped=[];
    function showRecords(container, ids) {
      container.replaceChildren();
      const list=node('ul',undefined,'map-record-list'), state=node('p','Loading records…','muted');
      state.setAttribute('role','status');
      const more=node('button','Load more','secondary');more.type='button';more.hidden=true;
      container.append(list,state,more);let offset=0;
      async function load() {
        more.disabled=true;state.textContent='Loading records…';
        const requested=ids.slice(offset,offset+25);
        const params=new URLSearchParams({return_to:location.pathname+location.search});
        requested.forEach(id=>params.append('id',id));
        try {
          const url=new URL(mapElement.dataset.recordsUrl,location.origin);
          params.forEach((value,key)=>url.searchParams.append(key,value));
          const response=await fetch(url,{credentials:'same-origin'});
          if(!response.ok || response.redirected)throw Error();
          const data=await response.json();
          data.records.forEach(r=>{
            const item=node('li'),link=node('a',r.reference+' · '+r.title);link.href=r.url;
            item.append(link,node('small',labels[r.kind]+' · '+r.status+(r.rag?' · '+r.rag:'')));
            if(r.explanation)item.lastChild.title=r.explanation;
            item.append(node('small',(r.kind==='feedback'?'Feedback owner: ':'Owner / raised by: ')+r.owner));
            if(r.location)item.append(node('small',r.location));
            if(r.headcodes)item.append(node('small','Headcodes: '+r.headcodes));
            list.append(item);
          });
          offset+=requested.length;
          state.textContent=list.children.length+' '+(list.children.length===1?'record':'records')+' loaded'+(data.records.length<requested.length?' · some records are no longer available.':'.');
          more.textContent='Load more';more.hidden=offset>=ids.length;
        } catch(error) {state.textContent='Records could not be loaded. Please retry or sign in again.';more.textContent='Retry';more.hidden=false;}
        more.disabled=false;
      }
      more.addEventListener('click',load);
      if(ids.length)load();else state.textContent='No matching records.';
    }
    function redraw() {
      markers.clearLayers();
      const selected=new Set(checks.length ? checks.filter(c=>c.checked).map(c=>c.value) : records.map(r=>r.kind));
      const visible=records.filter(r=>selected.has(r.kind));
      const groups=new Map();let plotted=0;unmapped=[];
      visible.forEach(r=>{
        if(!coordinates(r.lat,r.lon)){unmapped.push(r.id);return;}
        plotted++;
        const key=r.lat.toFixed(6)+','+r.lon.toFixed(6);
        if(!groups.has(key))groups.set(key,[]);
        groups.get(key).push(r);
      });
      groups.forEach(rows=>{
        const first=rows[0],kind=rows.every(r=>r.kind===first.kind)?first.kind:'mixed';
        L.marker([first.lat,first.lon],{icon:icon(kind,rows.length),title:rows.length+' records at '+(first.location||'recorded location'),keyboard:true})
          .bindPopup(()=>{
            const popup=node('div',undefined,'record-map-popup');
            popup.append(node('strong',first.location||'Recorded location'));
            const content=node('div');popup.append(content);showRecords(content,rows.map(r=>r.id));return popup;
          },{maxWidth:380}).addTo(markers);
      });
      document.querySelector('[data-map-summary]').textContent=`${visible.length} records · ${plotted} mapped at ${groups.size} locations · ${unmapped.length} without a map pin.`;
      const button=document.querySelector('[data-show-unmapped]');
      button.textContent=`View records without map pins (${unmapped.length})`;button.hidden=!unmapped.length;
      document.querySelector('[data-unmapped-panel]').hidden=true;
      checks.forEach(check=>{document.querySelector(`[data-type-count="${check.value}"]`).textContent=visible.filter(r=>r.kind===check.value).length;});
    }
    document.querySelector('[data-show-unmapped]').addEventListener('click',()=>{
      document.querySelector('[data-unmapped-panel]').hidden=false;
      showRecords(document.querySelector('[data-unmapped-records]'),unmapped);
    });
    document.querySelectorAll('[data-headcode-links]').forEach(panel=>panel.addEventListener('toggle',()=>{
      if(panel.open)showRecords(panel.querySelector('[data-linked-records]'),JSON.parse(panel.dataset.recordIds));
    }));
    function fit() { if(markers.getLayers().length)map.fitBounds(markers.getBounds(),{padding:[36,36],maxZoom:13}); }
    checks.forEach(check=>check.addEventListener('change',redraw));
    document.querySelector('[data-fit-map]').addEventListener('click',fit);
    redraw(); fit();
    const search=document.querySelector('[data-headcode-search]'),issues=document.querySelector('[data-headcode-issues]');
    function filterHeadcodes() {
      let count=0;
      document.querySelectorAll('[data-headcode]').forEach(row=>{
        row.hidden=!row.dataset.headcode.includes(search.value.trim().toUpperCase()) || (issues.checked && Number(row.dataset.unplanned)===0);
        if(!row.hidden)count++;
      });
      document.querySelectorAll('[data-operator-column]').forEach(column=>{column.hidden=![...column.querySelectorAll('[data-headcode]')].some(row=>!row.hidden);});
      document.querySelector('[data-headcode-empty]').hidden=count>0;
    }
    search?.addEventListener('input',filterHeadcodes);issues?.addEventListener('change',filterHeadcodes);
  }
  pickers.forEach(picker=>{
    picker.dataset.mapBound = 'true';
    const mode=picker.querySelector('[data-location-mode]'),search=picker.querySelector('[data-location-search]'),results=picker.querySelector('[data-location-results]');
    const status=picker.querySelector('[data-location-search-status]'),panel=picker.querySelector('[data-location-map-panel]');
    const emptySearchHelp=status.textContent;
    const locationId=picker.querySelector('[data-location-id]'),manualToggle=picker.querySelector('[data-location-manual-toggle]');
    const choices=new Map([...results.options].map(o=>[o.value,{id:o.dataset.id,name:o.dataset.name,lat:Number(o.dataset.lat),lon:Number(o.dataset.lon)}]));
    const lat=picker.querySelector('[name=location_latitude]'),lon=picker.querySelector('[name=location_longitude]'),name=picker.querySelector('[name=location_detail]');
    const pinStatus=picker.querySelector('[data-pin-status]');
    let map,marker,timer,controller;
    function hasPin() { return lat.value!=='' && lon.value!=='' && coordinates(Number(lat.value),Number(lon.value)); }
    function paintPin(fit=false) {
      if(marker && map)map.removeLayer(marker);marker=null;
      if(hasPin()) {
        if(map) { marker=L.marker([Number(lat.value),Number(lon.value)],{icon:icon('manual'),title:'Selected location'}).addTo(map);if(fit)map.setView(marker.getLatLng(),13); }
        pinStatus.textContent='Map position recorded.';
      } else pinStatus.textContent='No map pin recorded. This location will remain in the list but will not be plotted.';
    }
    function setPin(point) {
      if(mode.value!=='manual') { pinStatus.textContent='Choose Manual location / map pin to adjust this position.'; return; }
      if(!coordinates(point.lat,point.lng))return;
      lat.value=point.lat.toFixed(6);lon.value=point.lng.toFixed(6);paintPin();
    }
    function refresh() {
      picker.querySelector('[data-catalogue-fields]').hidden=mode.value==='manual';
      manualToggle.textContent=mode.value==='manual'?'Use rail-location search':'Add a manual location / map pin';
      manualToggle.setAttribute('aria-expanded',String(mode.value==='manual'));
      picker.querySelector('[data-manual-fields]').hidden=mode.value!=='manual';
      panel.hidden=mode.value!=='manual' && !locationId.value;
      picker.querySelector('[data-use-map-centre]').disabled=mode.value!=='manual';
      picker.querySelector('[data-clear-map-pin]').disabled=mode.value!=='manual';
      if(map) {map.invalidateSize();paintPin();}
    }
    panel.addEventListener('toggle',()=>{
      if(!panel.open)return;
      if(!map) {map=createMap(picker.querySelector('[data-location-map]'));map.on('click',event=>setPin(event.latlng));}
      map.invalidateSize();paintPin(true);
    });
    function applySelection(chosen) {
      locationId.value=chosen.id;mode.value='catalogue';name.value=chosen.name;
      lat.value=chosen.lat;lon.value=chosen.lon;refresh();paintPin(true);
      status.textContent='Selected: '+chosen.name+' · '+chosen.id+'.';
    }
    manualToggle.addEventListener('click',()=>{
      clearTimeout(timer);controller?.abort();
      if(mode.value==='manual') {
        const chosen=choices.get(search.value);
        if(chosen)applySelection(chosen);
        else {mode.value='';search.value='';locationId.value='';name.value='';lat.value='';lon.value='';}
      } else {mode.value='manual';panel.open=true;}
      refresh();
      (mode.value==='manual'?name:search).focus();
    });
    picker.querySelector('[data-use-map-centre]').addEventListener('click',()=>{if(map)setPin(map.getCenter());});
    picker.querySelector('[data-clear-map-pin]').addEventListener('click',()=>{if(mode.value==='manual'){lat.value='';lon.value='';paintPin();}});
    [lat,lon].forEach(field=>field.addEventListener('change',()=>paintPin(true)));
    search.addEventListener('input',()=>{
      clearTimeout(timer);controller?.abort();
      const chosen=choices.get(search.value);
      if(chosen){applySelection(chosen);return;}
      const query=search.value.trim();
      locationId.value='';name.value='';lat.value='';lon.value='';mode.value=query?'catalogue':'';
      refresh();paintPin();
      if(query.length<2){results.replaceChildren();status.textContent=query?'Type at least two characters to search.':emptySearchHelp;return;}
      timer=setTimeout(async()=>{
        controller=new AbortController();status.textContent='Searching rail locations…';
        try {
          const response=await fetch(picker.dataset.searchUrl+'?q='+encodeURIComponent(query),{signal:controller.signal,credentials:'same-origin'});
          if(!response.ok)throw Error();
          const data=await response.json();
          choices.clear();
          const options=data.locations.map(r=>{
            const label=r.name+' · '+r.id+(r.crs?' / '+r.crs:'');choices.set(label,r);
            const option=new Option(label,label);option.dataset.id=r.id;return option;
          });
          results.replaceChildren(...options);
          status.textContent=data.locations.length?'Select a location from the matching list'+(data.locations.length===40?' · refine your search for more specific matches.':'.'):'No matching rail locations. Try another name or add a manual location.';
        } catch(error) {if(error.name!=='AbortError')status.textContent='Location search is unavailable. Try again or add a manual location.';}
      },250);
    });
    search.addEventListener('change',()=>{const chosen=choices.get(search.value);if(chosen)applySelection(chosen);});
    refresh();paintPin();
  });
}
initialiseRailMaps();
