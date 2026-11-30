/* Home's approved three-screen contract. Synthetic transit stays in the browser. */
const {chromium,webkit}=require('playwright');
const {default:AxeBuilder}=require('@axe-core/playwright');
const assert=require('node:assert/strict'),fs=require('node:fs');
const base=process.env.AYO_TEST_URL||'http://127.0.0.1:5098';
async function setup(browser,{width=390,language='en',remember=false,permission='prompt',geoError=null,gps={latitude:43,longitude:-88}}={}){
 const context=await browser.newContext({viewport:{width,height:900},hasTouch:width<=768,serviceWorkers:'block',reducedMotion:'no-preference'}),page=await context.newPage();const errors=[];page.on('pageerror',e=>errors.push(e.message));
 await page.clock.install({time:new Date()});
 await page.addInitScript(({language,remember,permission,geoError,gps})=>{localStorage.setItem('ayo-language',JSON.stringify(language));if(remember)localStorage.setItem('ayo-home-location-mode','gps');window.geoCalls=0;Object.defineProperty(navigator,'geolocation',{configurable:true,value:{getCurrentPosition(ok,no){geoCalls++;if(typeof geoError==='number')no({code:geoError});else ok({coords:{...gps,accuracy:10}});}}});if(geoError==='unsupported')Object.defineProperty(navigator,'geolocation',{configurable:true,value:undefined});if(geoError==='insecure')Object.defineProperty(window,'isSecureContext',{configurable:true,value:false});Object.defineProperty(navigator,'permissions',{configurable:true,value:permission==='unsupported'?undefined:{query:async()=>({state:permission})}});},{language,remember,permission,geoError,gps});
 const now=Math.floor(Date.now()/1000),points=[20,40,80,160,250,600,900,1400];
 const stops=points.map((distance,i)=>({stop_id:String(i+1),name:'OFFICIAL STOP '+(i+1),latitude:43+distance/111195,longitude:-88,distance_meters:distance,scheduled_directions:[{route_id:'19',route_number:'19',headsign:'Official North destination',direction_id:'0'}]}));
 const d={trip_id:'T1',route_id:'19',route_number:'19',service_date:'20261115',stop_sequence:'4',stop_id:'1',trip_headsign:'Official North destination',direction_id:'0',scheduled_epoch:now+600,prediction_at:now+180,prediction_reported_at:now,data_type:'realtime',prediction_kind:'arrival'};
 const flags={delayedStop:false,noStops:false,feed:true,busDate:true,qualified:false,busFresh:true,busLatitude:43.001,noArrivals:false,offlineAPI:false};let discoveryCalls=0;const weatherPoints=[],walkingRequests=[];let nearbyPoint;
 await page.route('**/*',r=>{
  const u=new URL(r.request().url()),json=data=>r.fulfill({json:data});if(u.hostname==='api.open-meteo.com'){
   weatherPoints.push([u.searchParams.get('latitude'),u.searchParams.get('longitude')]);
   assert.equal(r.request().headers().referer,undefined);
   return json({current:{time:now,temperature_2m:32,weather_code:0,is_day:1}});
  }
  if(u.origin!==new URL(base).origin)return r.abort();
  if(u.pathname==='/api/walking-route'){
   walkingRequests.push(r.request().postDataJSON());
   return json({source:'Geoapify',mode:'walking',stop_id:'1',distance_meters:50,duration_seconds:60,points:[[gps.latitude,gps.longitude],[stops[0].latitude,stops[0].longitude]],retrieved_at:now+900,basemap:false});
  }if(flags.offlineAPI&&u.pathname.startsWith('/api/'))return r.abort();
  if(u.pathname==='/api/explore/stops'){discoveryCalls++;if(u.searchParams.has('lat'))nearbyPoint=[Number(u.searchParams.get('lat')),Number(u.searchParams.get('lon'))];const radius=Number(u.searchParams.get('radius')||.5);const rows=flags.noStops?[]:u.searchParams.has('lat')?stops.filter(s=>s.distance_meters<=radius*1609.344):stops;return json({stops:rows,total:rows.length,next_offset:null,retrieved_at:now,source:'MCTS GTFS'});}
  if(u.pathname.startsWith('/api/explore/stops/')){const found=stops.find(s=>s.stop_id===u.pathname.split('/').pop())||stops[0];if(flags.delayedStop&&u.pathname.endsWith('/1'))return new Promise(resolve=>setTimeout(()=>resolve(json(found)),200));return json(found);}
  if(u.pathname==='/api/journey-locations')return json({locations:u.searchParams.get('q').includes('missing')?[]:[stops[0]]});
  if(/\/api\/stops\/\d+\/departures$/.test(u.pathname))return json({realtime_status:flags.feed?'fresh':'stale_or_invalid',feed_timestamp:now,retrieved_at:now,departures:flags.noArrivals?[]:[{...d,stop_id:u.pathname.split('/')[3],trip_id:'T3',data_type:'scheduled',prediction_at:null,scheduled_epoch:now+360},{...d,stop_id:u.pathname.split('/')[3],trip_id:'T2',prediction_at:now+300},{...d,stop_id:u.pathname.split('/')[3]}],total_departures:3,truncated:false});
  if(u.pathname==='/api/trips/T1/vehicle'&&flags.vehicleReason)return json({status:'unavailable',reason:flags.vehicleReason,feed_fresh:flags.vehicleReason!=='stale_vehicle_feed',feed_timestamp:now,buses:[]});
  if(u.pathname==='/api/buses'||u.pathname==='/api/trips/T1/vehicle')return json({feed_fresh:true,feed_timestamp:now,buses:[{bus_id:'chosen',route:'19',trip_id:'T1',trip_start_date:flags.busDate?'20261115':null,qualified_service_date:flags.qualified?'20261115':null,service_date_basis:flags.qualified?'unique_active_gtfs_occurrence':null,direction_id:'0',latitude:flags.busLatitude,longitude:-88,reported_at:flags.busFresh?now:now-500},{bus_id:'other',route:'19',trip_id:'OTHER',trip_start_date:'20261115',latitude:43.9,longitude:-88,reported_at:now}]});
  if(u.pathname==='/api/trips/T1/shape')return json({trip_id:'T1',route_id:'19',points:[[43,-88],[43.001,-88]],geometry_scope:'full_scheduled_trip'});
  if(u.pathname==='/api/stops/search')return json({stops:[{stop_id:'1',stop_name:stops[0].name,stop_lat:43,stop_lon:-88}]});
  if(u.pathname.startsWith('/api/'))return json({schedule_active_today:true,live_voice_available:false,configured:false,status:'fresh',alerts:[],reports:[],routes:[]});
  return r.continue();
 });
 await page.goto(base,{waitUntil:'load'});await page.evaluate(()=>AyoI18n.ready);await page.waitForFunction(()=>window.AyoHome);
 return {context,page,flags,errors,now,stops,weatherPoints,walkingRequests,nearbyPoint:()=>nearbyPoint,discovery:()=>discoveryCalls,close:async()=>{await page.unrouteAll({behavior:'wait'});await context.close();}};
}
async function only(page,id){assert.equal(await page.locator('[data-home-screen]:visible').count(),1);assert.equal(await page.locator(id).isVisible(),true);}
(async()=>{for(const [engine,type]of [['chromium',chromium],['webkit',webkit]]){
 const browser=await type.launch({headless:true,...(engine==='chromium'&&process.env.AYO_CHROME_PATH?{executablePath:process.env.AYO_CHROME_PATH}:{})});
 try{
 for(const width of (process.env.AYO_HOME_WIDTHS?process.env.AYO_HOME_WIDTHS.split(',').map(Number):[320,390,768,1440]))for(const language of ['en','es']){
  const f=await setup(browser,{width,language}),{page:p,flags}=f,t=(en,es)=>language==='es'?es:en;
  await only(p,'#homeWelcome');assert.equal(await p.evaluate(()=>geoCalls),0);assert.equal(await p.locator('#map').isVisible(),false);assert.equal(await p.locator('.app-nav>a,.app-nav>button').count(),5);
  if(process.env.AYO_HOME_SHOTS&&language==='en'&&width===390){fs.mkdirSync(process.env.AYO_HOME_SHOTS,{recursive:true});await p.screenshot({path:`${process.env.AYO_HOME_SHOTS}/${engine}-welcome.png`});}
  await p.locator('#homeLocate').click();await p.locator('.home-stop-card').first().waitFor();await only(p,'#homeNearby');assert.equal(await p.evaluate(()=>geoCalls),1);assert.equal(await p.locator('.home-stop-card').count(),5);assert.deepEqual(await p.locator('.home-stop-card').evaluateAll(nodes=>nodes.map(n=>n.dataset.stopId)),['1','2','3','4','5']);
  assert.equal(await p.locator('#homeRadius').getAttribute('min'),'0.1');assert.equal(await p.locator('#homeRadius').getAttribute('max'),'3');assert.equal(await p.locator('#homeRadius').inputValue(),'0.5');assert.equal(await p.locator('#homeRadius').getAttribute('step'),'0.1');
  await p.locator('#homeMoreStops').click();assert.equal(await p.locator('.home-stop-card').count(),6);
  const left=await p.locator('#homeRadiusBus').evaluate(n=>n.getBoundingClientRect().x);await p.locator('#homeRadius').evaluate(n=>{n.value='3';n.dispatchEvent(new Event('input',{bubbles:true}));});await p.clock.runFor(120);await new Promise(resolve=>setTimeout(resolve,120));assert.ok(await p.locator('#homeRadiusBus').evaluate(n=>n.getBoundingClientRect().x)>left);assert.match(await p.locator('#homeRadiusControl').getAttribute('class'),/is-moving/);await p.clock.runFor(500);await p.waitForFunction(()=>AyoHome.radius===3&&document.querySelectorAll('.home-stop-card').length===5);await p.locator('#homeMoreStops').click();assert.equal(await p.locator('.home-stop-card').count(),8);if(width<=768){await p.locator('#homeRadius').scrollIntoViewIfNeeded();const track=await p.locator('#homeRadius').boundingBox();await p.touchscreen.tap(track.x+track.width/2,track.y+22);assert.ok(Number(await p.locator('#homeRadius').inputValue())>=1.4&&Number(await p.locator('#homeRadius').inputValue())<=1.7);await p.clock.runFor(500);}
  await p.locator('#homeRadius').focus();await p.locator('#homeRadius').press('Home');assert.equal(await p.locator('#homeRadius').inputValue(),'0.1');await p.clock.runFor(500);await p.waitForFunction(()=>document.querySelectorAll('.home-stop-card').length===4);
  await p.emulateMedia({reducedMotion:'reduce'});await p.locator('#homeRadius').press('ArrowRight');assert.equal(await p.locator('#homeRadius').inputValue(),'0.2');assert.equal(await p.locator('.home-exhaust').evaluate(n=>getComputedStyle(n).animationName),'none');await p.clock.runFor(500);await p.waitForFunction(()=>document.querySelectorAll('.home-stop-card').length===5);
  await p.locator('.home-stop-card .home-star').first().click();await p.waitForFunction(()=>document.querySelector('.home-stop-card .home-star').getAttribute('aria-pressed')==='true');assert.equal(await p.locator('.home-stop-card .home-star').first().getAttribute('aria-pressed'),'true');assert.equal(await p.evaluate(()=>JSON.parse(localStorage.getItem('ayo-workspace-favorites')).stops[0].id),'1');
  const stored=await p.evaluate(()=>Object.fromEntries(Object.entries(localStorage).filter(([key])=>key.startsWith('ayo-home'))));assert.deepEqual(stored,{'ayo-home-location-mode':'gps'});
  if(process.env.AYO_HOME_SHOTS&&language==='en'&&width===390)await p.screenshot({path:`${process.env.AYO_HOME_SHOTS}/${engine}-nearby.png`});
  await p.locator('.home-stop-open').first().click();await p.locator('.home-arrival').first().waitFor();await only(p,'#homeSelected');assert.equal(await p.locator('.home-arrival').count(),3);assert.deepEqual(await p.locator('.home-arrival').evaluateAll(nodes=>nodes.map(n=>n.dataset.tripKey.split('|')[0])),['T1','T2','T3']);
  const first=p.locator('.home-arrival').first();assert.match(await first.locator('.home-countdown').innerText(),/^3 min$/);await first.locator(':scope>summary').click();assert.match(await first.locator('dl').innerText(),/OFFICIAL STOP 1/);assert.match(await first.locator('dl').innerText(),/Official North destination/);
  assert.equal(await p.locator('.home-live-map').count(),0);await first.getByRole('button',{name:t('Show Live Bus Location','Ver ubicación del autobús'),exact:true}).click();await p.locator('.home-live-map').waitFor();assert.ok(await p.locator('.home-live-map .leaflet-control-zoom-in').evaluate(n=>n.getBoundingClientRect().height>=44));assert.equal(await p.evaluate(()=>Object.values(AyoHome.map._layers).filter(l=>l instanceof L.Marker).length),1);assert.equal(await p.evaluate(()=>Object.values(AyoHome.map._layers).filter(l=>l instanceof L.CircleMarker).length),1);
  await p.evaluate(()=>AyoHome.map.panBy([20,20],{animate:false}));const center=await p.evaluate(()=>AyoHome.map.getCenter());flags.busLatitude=43.002;await p.clock.fastForward(16000);await p.waitForFunction(()=>Object.values(AyoHome.map._layers).some(l=>l instanceof L.Marker&&l.getLatLng().lat===43.002));assert.deepEqual(await p.evaluate(()=>AyoHome.map.getCenter()),center);await p.evaluate(()=>window.originalHomeMap=AyoHome.map);await p.clock.fastForward(31000);await p.waitForFunction(()=>AyoHome.map&&AyoHome.map===originalHomeMap);assert.deepEqual(await p.evaluate(()=>AyoHome.map.getCenter()),center);
  await first.getByRole('button',{name:t('Hide Live Bus Location','Ocultar ubicación del autobús'),exact:true}).click();assert.equal(await p.locator('.home-live-map').count(),0);flags.busDate=false;await first.getByRole('button',{name:t('Show Live Bus Location','Ver ubicación del autobús'),exact:true}).click();await p.waitForFunction(()=>document.querySelector('.home-live-shell').textContent.includes(document.documentElement.lang==='es'?'No hay un vehículo':'No reliably matched'));assert.equal(await p.locator('.home-live-map').count(),0);await first.getByRole('button',{name:t('Hide Live Bus Location','Ocultar ubicación del autobús'),exact:true}).click();flags.qualified=true;await first.getByRole('button',{name:t('Show Live Bus Location','Ver ubicación del autobús'),exact:true}).click();await p.locator('.home-live-map').waitFor();assert.ok(await p.locator('.home-live-map .leaflet-control-zoom-in').evaluate(n=>n.getBoundingClientRect().height>=44));assert.equal(await p.evaluate(()=>Object.values(AyoHome.map._layers).filter(l=>l instanceof L.Marker).length),1);await first.getByRole('button',{name:t('Hide Live Bus Location','Ocultar ubicación del autobús'),exact:true}).click();flags.busDate=true;flags.qualified=false;
  if(width===390){
   const reasons=[
    ['vehicle_not_reported','no vehicle position','no informa la posición'],
    ['stale_vehicle_feed','positions are out of date','están desactualizadas'],
    ['vehicle_feed_unavailable','temporarily unavailable','no están disponibles por el momento'],
    ['stale_vehicle_position','no recent GPS update','actualización reciente del GPS'],
    ['vehicle_route_mismatch','a different route','otra ruta'],
    ['vehicle_direction_mismatch','a different direction','otro sentido de viaje'],
    ['vehicle_service_date_mismatch','service date','fecha de servicio'],
    ['ambiguous_vehicle_match','more than one possible bus','más de un autobús'],
    ['vehicle_trip_unverified','this scheduled trip','viaje programado'],
   ];
   for(const [reason,en,es] of reasons){
    flags.vehicleReason=reason;
    await first.getByRole('button',{name:t('Show Live Bus Location','Ver ubicación del autobús'),exact:true}).click();
    await first.locator('.home-live-shell [role=status]').filter({hasText:t(en,es)}).waitFor();
    assert.equal(await first.locator('.home-bus-marker').count(),0);
    assert.equal(await first.locator('.home-data-label').innerText(),t('Live · predicted arrival','En vivo · llegada estimada'));
    await first.getByRole('button',{name:t('Hide Live Bus Location','Ocultar ubicación del autobús'),exact:true}).click();
   }
   flags.vehicleReason=null;
  }
  await p.getByRole('button',{name:t('Walk to This Stop','Caminar hasta esta parada'),exact:true}).click();const google=new URL(await p.locator('#homeWalkLinks').getByRole('link',{name:'Google Maps'}).getAttribute('href'));assert.equal(google.searchParams.get('origin'),'43,-88');assert.equal(google.searchParams.get('travelmode'),'walking');assert.match(google.searchParams.get('destination'),/,-88$/);assert.equal(await p.locator('.home-warning').count(),0);
  await p.clock.fastForward(45000);await p.waitForFunction(()=>document.querySelector('.home-arrival[data-trip-key^="T1|"] .home-countdown').textContent==='2 min');flags.feed=false;await p.locator('#homeRefreshArrivals').click();await p.waitForFunction(()=>[...document.querySelectorAll('.home-arrival .home-data-label')].length===3&&[...document.querySelectorAll('.home-arrival .home-data-label')].every(n=>n.textContent.includes(document.documentElement.lang==='es'?'Programado':'Scheduled')));assert.equal(await p.locator('.home-arrival .home-data-label').filter({hasText:t('Scheduled','Programado')}).count(),3);assert.match(await p.locator('#homeArrivalFreshness').innerText(),t(/stale or unavailable/,/antiguos o no/));
  if(process.env.AYO_HOME_SHOTS&&language==='en'&&width===390)await p.screenshot({path:`${process.env.AYO_HOME_SHOTS}/${engine}-selected.png`});
  await p.locator('#homeBackStops').click();await only(p,'#homeNearby');assert.equal(await p.locator('#homeRadius').inputValue(),'0.2');assert.equal(await p.evaluate(()=>geoCalls),1);
  await p.locator('.app-nav [data-view=trip]').click();assert.equal(await p.locator('#planFrom').isVisible(),true);await p.locator('.app-nav [data-view=alerts]').click();assert.equal(await p.locator('#alertsHost').isVisible(),true);await p.locator('.app-nav [data-view=saved]').click();assert.ok((await p.locator('#savedContent input').evaluateAll(nodes=>nodes.map(n=>n.value))).includes('OFFICIAL STOP 1'));assert.equal(await p.locator('[data-primary-ai]').getAttribute('href'),'/ai');await p.locator('.app-nav [data-view=stops]').click();
  assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));for(const screen of ['nearby','selected']){if(screen==='selected')await p.locator('.home-stop-open').first().click();const axe=await new AxeBuilder({page:p}).withTags(['wcag2a','wcag2aa','wcag21aa']).analyze();assert.deepEqual(axe.violations.map(v=>({id:v.id,nodes:v.nodes.map(n=>n.target)})),[]);}
  assert.deepEqual(f.errors,[]);console.log('PASS Home',engine,language,width,'three screens, radius, sorting, favorites, countdown, verified map, walking links, navigation and accessibility');await f.close();
 }
 // Real Home controls preserve full GPS precision for transit and share it for walking only after consent.
 const gps={latitude:43.003741,longitude:-88.004292};
 const privacy=await setup(browser,{gps});
 const p=privacy.page;
 const externalNavigations=[];
 await privacy.context.route(/^https:\/\/(maps\.apple\.com|www\.google\.com\/maps)\//,r=>{
  assert.equal(r.request().headers().referer,undefined);
  externalNavigations.push(new URL(r.request().url()));
  return r.fulfill({contentType:'text/html',body:'<title>Isolated map fixture</title>'});
 });
 await p.waitForFunction(()=>document.querySelector('#weatherWidget').dataset.availability==='current');
 assert.deepEqual(privacy.weatherPoints,[['43.04','-87.91']]);
 const selectedWeather=p.waitForResponse(r=>new URL(r.url()).hostname==='api.open-meteo.com');
 await p.locator('#homeLocate').click();
 await p.locator('.home-stop-card').first().waitFor();
 assert.deepEqual(privacy.nearbyPoint(),[gps.latitude,gps.longitude]);
 await p.clock.runFor(400);
 await selectedWeather;
 assert.deepEqual(privacy.weatherPoints.at(-1),['43','-88']);
 const refreshedWeather=p.waitForResponse(r=>new URL(r.url()).hostname==='api.open-meteo.com');
 await p.clock.fastForward(15*60*1000);
 await refreshedWeather;
 assert.deepEqual(privacy.weatherPoints,[['43.04','-87.91'],['43','-88'],['43','-88']]);
 await p.locator('.home-stop-open').first().click();
 await p.getByRole('button',{name:'Walk to This Stop',exact:true}).click();
 assert.deepEqual(privacy.walkingRequests,[]);
 assert.deepEqual(externalNavigations,[]);
 const link=p.locator('#homeWalkLinks').getByRole('link',{name:'Apple Maps'});
 assert.equal(await link.getAttribute('aria-describedby'),'home-walk-disclosure');
 assert.match(await p.locator('#home-walk-disclosure').innerText(),/Apple Maps or Google Maps.*precise coordinates/);
 const appleURL=new URL(await link.getAttribute('href'));
 assert.equal(appleURL.hostname,'maps.apple.com');
 assert.equal(appleURL.searchParams.get('saddr'),`${gps.latitude},${gps.longitude}`);
 assert.equal(appleURL.searchParams.get('daddr'),`${privacy.stops[0].latitude},${privacy.stops[0].longitude}`);
 // Playwright's macOS WebKit does not expose the Apple Maps app handoff as a popup.
 if(engine==='chromium'){
  const popupPromise=privacy.context.waitForEvent('page');
  await link.click();
  const popup=await popupPromise;
  await popup.waitForLoadState('domcontentloaded');
  assert.deepEqual(externalNavigations.map(url=>url.href),[appleURL.href]);
  await popup.close();
 }
 const navigationCount=externalNavigations.length;
 await p.getByRole('button',{name:'Share location and show walking route',exact:true}).click();
 await p.getByRole('region',{name:'Walking route map'}).waitFor();
 assert.deepEqual(privacy.walkingRequests,[{...gps,stop_id:'1',consent:true}]);
 await p.locator('#homeLegacyTools > summary').click();
 const stopOnly=p.getByRole('link',{name:'Walking directions on Google Maps',exact:true});
 await stopOnly.waitFor();
 assert.equal(await stopOnly.getAttribute('aria-describedby'),'rider-walk-disclosure');
 assert.equal(await p.locator('#rider-walk-disclosure').isVisible(),true);
 const stopOnlyURL=new URL(await stopOnly.getAttribute('href'));
 assert.equal(stopOnlyURL.searchParams.get('origin'),null);
 assert.equal(stopOnlyURL.searchParams.get('destination'),'43,-88');
 assert.equal(externalNavigations.length,navigationCount);
 assert.deepEqual(privacy.errors,[]);
 await privacy.close();
 console.log('PASS Home',engine,'rounded initial, selected and periodic weather, precise nearby GPS and explicit walking consent');
 // Returning permissions and manual/error paths use new isolated profiles.
 for(const permission of ['granted','denied','unsupported']){const f=await setup(browser,{remember:permission!=='granted',permission});if(permission==='granted'){await f.page.locator('.home-stop-card').first().waitFor();await only(f.page,'#homeNearby');assert.equal(await f.page.evaluate(()=>geoCalls),1);}else{await only(f.page,'#homeWelcome');assert.equal(await f.page.evaluate(()=>geoCalls),0);}await f.close();}
 for(const geoError of [1,2,3,'unsupported','insecure']){const f=await setup(browser,{geoError});await f.page.locator('#homeLocate').click();await only(f.page,'#homeWelcome');assert.match(await f.page.locator('#homeStatus').innerText(),geoError===1?/permission denied/:geoError===2?/unavailable/:geoError===3?/timed out/:geoError==='unsupported'?/unsupported/:/HTTPS/);assert.equal(await f.page.locator('#homeLocationForm').isVisible(),true);await f.close();}
 const empty=await setup(browser);empty.flags.noStops=true;await empty.page.locator('#homeLocate').click();await empty.page.waitForFunction(()=>document.querySelector('#homeStopsList').textContent.includes('No bus stops'));await only(empty.page,'#homeNearby');assert.equal(await empty.page.locator('#homeRadius').isVisible(),true);await empty.close();
 const race=await setup(browser);race.flags.delayedStop=true;await race.page.evaluate(()=>Promise.all([AyoHome.openStop('1'),AyoHome.openStop('2')]));assert.equal(await race.page.evaluate(()=>AyoHome.selectedStop.stop_id),'2');assert.match(await race.page.locator('#homeStopTitle').innerText(),/OFFICIAL STOP 2/);await race.close();
 const manual=await setup(browser);await manual.page.locator('#homeManual').click();await manual.page.locator('#homeLocationQuery').fill('missing location');await manual.page.locator('#homeLocationForm').getByRole('button',{name:'Search locations',exact:true}).click();await manual.page.waitForFunction(()=>document.querySelector('#homeStatus').textContent.includes('No matching location'));await only(manual.page,'#homeWelcome');await manual.page.locator('#homeLocationQuery').fill('Official');await manual.page.locator('#homeLocationForm').getByRole('button',{name:'Search locations',exact:true}).click();await manual.page.locator('#homeLocationMatches button').first().click();await manual.page.locator('.home-stop-card').first().waitFor();await only(manual.page,'#homeNearby');assert.equal(await manual.page.evaluate(()=>geoCalls),0);manual.flags.noArrivals=true;await manual.page.locator('.home-stop-open').first().click();await manual.page.waitForFunction(()=>document.querySelector('#homeArrivals').textContent.includes('No upcoming buses'));manual.flags.offlineAPI=true;await manual.page.locator('#homeRefreshArrivals').click();await manual.page.waitForFunction(()=>!document.querySelector('#homeStatus').textContent.includes('Loading arrivals'));assert.match(await manual.page.locator('#homeStatus').innerText(),/fetch|network|Network|Load failed/i);await manual.close();
 const suggest=await setup(browser);await suggest.page.locator('#homeManual').click();await suggest.page.locator('#homeLocationQuery').fill('Off');await suggest.page.clock.runFor(350);await suggest.page.locator('#homeLocationMatches button').first().waitFor();assert.equal(await suggest.page.evaluate(()=>AyoHome.location),null);await suggest.page.locator('#homeLocationMatches button').first().click();await suggest.page.locator('.home-stop-card').first().waitFor();assert.equal(await suggest.page.evaluate(()=>state.selectedLocation.kind),'manual');assert.match(await suggest.page.locator('#homeLocationIndicator').innerText(),/Location selected/);
 const beforeDiscovery=suggest.discovery();const beforeY=await suggest.page.evaluate(()=>scrollY);await suggest.page.locator('#homeRadius').evaluate(n=>{for(let i=1;i<=30;i++){n.value=String(i/10);n.dispatchEvent(new Event('input',{bubbles:true}));}});assert.equal(suggest.discovery(),beforeDiscovery);await suggest.page.clock.runFor(350);await suggest.page.waitForFunction(()=>!document.querySelector('#homeStopsList').hasAttribute('aria-busy')||document.querySelector('#homeStopsList').getAttribute('aria-busy')==='false');assert.equal(suggest.discovery(),beforeDiscovery+1);assert.equal(await suggest.page.evaluate(()=>scrollY),beforeY);
 await suggest.page.locator('.home-stop-open').first().click();await suggest.page.locator('.home-arrival').first().waitFor();await suggest.page.locator('.brand').click();await only(suggest.page,'#homeNearby');assert.equal(await suggest.page.evaluate(()=>AyoHome.location.kind),'manual');await suggest.page.locator('#homeChangeLocation').click();await suggest.page.locator('#homeManual').click();
 await suggest.page.evaluate(()=>AyoLocationSearch.registerProvider({id:'test-approved',approved:true,search:async()=>{throw Error('Provider unavailable');}}));await suggest.page.locator('#homeLocationQuery').fill('Official');await suggest.page.locator('#homeLocationForm').getByRole('button',{name:'Search locations',exact:true}).click();await suggest.page.locator('#homeLocationMatches button').first().waitFor();assert.match(await suggest.page.locator('#homeStatus').innerText(),/Some search sources/);await suggest.page.evaluate(()=>AyoLocationSearch.registerProvider({id:'test-approved',approved:true,search:async()=>[{name:'Verified provider result',latitude:43.01,longitude:-88}]}));await suggest.page.locator('#homeLocationQuery').fill('missing address');await suggest.page.locator('#homeLocationForm').getByRole('button',{name:'Search locations',exact:true}).click();await suggest.page.locator('#homeLocationMatches button').filter({hasText:'Verified provider result'}).click();await suggest.page.locator('.home-stop-card').first().waitFor();assert.equal(await suggest.page.evaluate(()=>AyoHome.location.latitude),43.01);await suggest.close();
 const unavailable=await setup(browser);unavailable.flags.offlineAPI=true;await unavailable.page.locator('#homeLocate').click();await unavailable.page.waitForFunction(()=>document.querySelector('#homeStopsList').textContent.includes('could not be loaded'));assert.doesNotMatch(await unavailable.page.locator('#homeStopsList').innerText(),/No bus stops found/);unavailable.flags.offlineAPI=false;await unavailable.page.getByRole('button',{name:'Retry nearby stops',exact:true}).click();await unavailable.page.locator('.home-stop-card').first().waitFor();await unavailable.close();
 for(const shortcut of ['#voiceShortcut','[data-primary-ai]']){const ai=await setup(browser);await ai.page.evaluate(()=>{window.microphoneRequests=0;if(navigator.mediaDevices)navigator.mediaDevices.getUserMedia=()=>{microphoneRequests++;throw Error('Unexpected microphone request');};window.SpeechRecognition=class{constructor(){microphoneRequests++;throw Error('Unexpected speech recognition');}};window.webkitSpeechRecognition=window.SpeechRecognition;});let micCalls=0;await ai.page.exposeFunction('recordMicrophoneRequest',()=>micCalls++);await ai.page.addInitScript(()=>{if(navigator.mediaDevices)navigator.mediaDevices.getUserMedia=()=>{window.recordMicrophoneRequest();throw Error('Unexpected microphone request');};window.SpeechRecognition=class{constructor(){window.recordMicrophoneRequest();throw Error('Unexpected speech recognition');}};window.webkitSpeechRecognition=window.SpeechRecognition;});assert.equal(await ai.page.evaluate(()=>microphoneRequests),0);await ai.page.locator(shortcut).click();await ai.page.waitForURL('**/ai');assert.equal(await ai.page.getByRole('heading',{name:'AYO AI',exact:true}).count(),1);assert.equal(await ai.page.locator('#featureWorkspace').count(),0);assert.equal(await ai.page.locator('#aiMessage').isDisabled(),false);assert.equal(await ai.page.locator('.app-nav a').count(),5);assert.equal(micCalls,0);assert.deepEqual(ai.errors,[]);const axe=await new AxeBuilder({page:ai.page}).withTags(['wcag2a','wcag2aa','wcag21aa']).analyze();assert.deepEqual(axe.violations.map(v=>v.id),[]);await ai.close();}
 console.log('PASS Home',engine,'returning permissions, denied/unavailable/timeout GPS, manual no-match/selection, empty arrivals and network failures');
 }finally{await browser.close();}
}})().catch(e=>{console.error(e);process.exitCode=1;});
