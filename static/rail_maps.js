/* Local reference data; only background image tiles leave the portal. */
(() => {
  'use strict';
  const mapElement = document.querySelector('[data-route-map]');
  const pickers = document.querySelectorAll('[data-location-picker]');
  if ((!mapElement && !pickers.length) || !window.L) return;
  const labels = {plan:'Plan',risk:'Risk',action:'Action',opportunity:'Problem statement'};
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
    const records=JSON.parse(document.querySelector('[data-map-records]').dataset.mapRecords);
    const checks=[...document.querySelectorAll('[data-map-type]')];
    const map=createMap(mapElement), markers=L.featureGroup().addTo(map);
    function redraw() {
      markers.clearLayers();
      const selected=new Set(checks.filter(c=>c.checked).map(c=>c.value));
      const visible=records.filter(r=>selected.has(r.kind));
      const groups=new Map(); let plotted=0;
      visible.forEach(r=>{
        if(!coordinates(r.lat,r.lon)) return;
        plotted++;
        const key=r.lat.toFixed(6)+','+r.lon.toFixed(6);
        if(!groups.has(key)) groups.set(key,[]);
        groups.get(key).push(r);
      });
      groups.forEach(rows=>{
        const first=rows[0],kind=rows.every(r=>r.kind===first.kind)?first.kind:'mixed';
        const popup=node('div',undefined,'record-map-popup');
        popup.append(node('strong',first.location||'Recorded location'));
        const list=node('ul');
        rows.forEach(r=>{
          const item=node('li'), link=node('a',r.reference+' · '+r.title);link.href=r.url;
          item.append(link,node('small',labels[r.kind]+' · '+r.status+(r.rag?' · '+r.rag:'')));
          if(r.headcodes) item.append(node('small','Headcodes: '+r.headcodes));
          list.append(item);
        });
        popup.append(list);
        L.marker([first.lat,first.lon],{icon:icon(kind,rows.length),title:rows.length+' records at '+(first.location||'recorded location'),keyboard:true}).bindPopup(popup,{maxWidth:380}).addTo(markers);
      });
      document.querySelector('[data-map-summary]').textContent=`${visible.length} records · ${plotted} mapped at ${groups.size} locations · ${visible.length-plotted} without a map pin (listed below).`;
      document.querySelector('[data-record-count]').textContent=visible.length;
      document.querySelector('[data-route-empty]').hidden=visible.length>0;
      document.querySelectorAll('[data-record-kind]').forEach(row=>{row.hidden=!selected.has(row.dataset.recordKind);});
      checks.forEach(check=>{document.querySelector(`[data-type-count="${check.value}"]`).textContent=visible.filter(r=>r.kind===check.value).length;});
    }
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
      document.querySelector('[data-headcode-empty]').hidden=count>0;
    }
    search.addEventListener('input',filterHeadcodes);issues.addEventListener('change',filterHeadcodes);
  }
  pickers.forEach(picker=>{
    const mode=picker.querySelector('[data-location-mode]'),search=picker.querySelector('[data-location-search]'),results=picker.querySelector('[data-location-results]');
    const status=picker.querySelector('[data-location-search-status]'),panel=picker.querySelector('[data-location-map-panel]');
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
      picker.querySelector('[data-catalogue-fields]').hidden=mode.value!=='catalogue';
      picker.querySelector('[data-manual-fields]').hidden=mode.value!=='manual';
      panel.hidden=!mode.value;
      picker.querySelector('[data-use-map-centre]').disabled=mode.value!=='manual';
      picker.querySelector('[data-clear-map-pin]').disabled=mode.value!=='manual';
      if(map) {map.invalidateSize();paintPin();}
    }
    panel.addEventListener('toggle',()=>{
      if(!panel.open)return;
      if(!map) {map=createMap(picker.querySelector('[data-location-map]'));map.on('click',event=>setPin(event.latlng));}
      map.invalidateSize();paintPin(true);
    });
    mode.addEventListener('change',refresh);
    picker.querySelector('[data-use-map-centre]').addEventListener('click',()=>{if(map)setPin(map.getCenter());});
    picker.querySelector('[data-clear-map-pin]').addEventListener('click',()=>{if(mode.value==='manual'){lat.value='';lon.value='';paintPin();}});
    [lat,lon].forEach(field=>field.addEventListener('change',()=>paintPin(true)));
    search.addEventListener('input',()=>{
      clearTimeout(timer);controller?.abort();
      const query=search.value.trim();
      if(query.length<2){status.textContent='Enter at least two characters to search.';return;}
      timer=setTimeout(async()=>{
        controller=new AbortController();status.textContent='Searching rail locations…';
        try {
          const response=await fetch(picker.dataset.searchUrl+'?q='+encodeURIComponent(query),{signal:controller.signal,credentials:'same-origin'});
          if(!response.ok)throw Error();
          const data=await response.json(),chosen=results.selectedOptions[0]?.cloneNode(true);
          const options=[new Option('Select a rail location','')];
          if(chosen?.value)options.push(chosen);
          data.locations.forEach(r=>{
            if(r.id===chosen?.value)return;
            const option=new Option(r.name+' · '+r.id+(r.crs?' / '+r.crs:''),r.id);
            option.dataset.lat=r.lat;option.dataset.lon=r.lon;option.dataset.name=r.name;options.push(option);
          });
          results.replaceChildren(...options);
          if(chosen?.value)results.value=chosen.value;
          status.textContent=data.locations.length+' results'+(data.locations.length===40?' · refine your search to see others.':'.')+' Directory: December 2025.';
        } catch(error) {if(error.name!=='AbortError')status.textContent='Location search is unavailable. Try again or use a manual location.';}
      },250);
    });
    results.addEventListener('change',()=>{
      const option=results.selectedOptions[0];
      if(option?.dataset.name){name.value=option.dataset.name;lat.value=option.dataset.lat;lon.value=option.dataset.lon;paintPin(true);}
    });
    refresh();paintPin();
  });
})();
