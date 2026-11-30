const {chromium,webkit}=require('playwright'),assert=require('node:assert/strict');const {default:AxeBuilder}=require('@axe-core/playwright');const fixture=require('../fixtures/journey.json');const base=process.env.AYO_TEST_URL||'http://127.0.0.1:5098';
(async()=>{for(const [engine,type]of [['Chrome',chromium],['WebKit',webkit]]){const browser=await type.launch({headless:true,...(engine==='Chrome'&&process.env.AYO_CHROME_PATH?{executablePath:process.env.AYO_CHROME_PATH}:{})});try{for(const width of [320,390,768,1440])for(const lang of ['en','es']){const context=await browser.newContext({viewport:{width,height:900},hasTouch:width<=768,serviceWorkers:'block',ignoreHTTPSErrors:base.startsWith('https://127.0.0.1:'),reducedMotion:'reduce'}),page=await context.newPage(),errors=[];page.on('pageerror',e=>errors.push(e.message));await page.clock.install({time:new Date(fixture.requested_at*1000)});await page.addInitScript(lang=>{localStorage.setItem('ayo-language',JSON.stringify(lang));window.gpsCalls=0;Object.defineProperty(navigator,'permissions',{configurable:true,value:{query:async()=>({state:'prompt'})}});Object.defineProperty(navigator,'geolocation',{configurable:true,value:{getCurrentPosition(ok,no){gpsCalls++;no({code:1});}}});},lang);let calls=[];const stops=[fixture.origin,fixture.destination];
await page.route('**/*',r=>{const u=new URL(r.request().url());if(u.origin!==base)return r.abort();const json=x=>r.fulfill({json:x});if(u.pathname==='/api/journey-locations')return json({locations:u.searchParams.has('lat')?stops.map(s=>({...s,distance_meters:100})):stops.filter(s=>s.name.toLowerCase().includes((u.searchParams.get('q')||'').toLowerCase()))});if(u.pathname==='/api/journeys'){calls.push(Object.fromEntries(u.searchParams));const departure=u.searchParams.get('depart_at');
if(!departure)return json(fixture);
const planned=Date.parse(departure)/1000,shift=planned-fixture.requested_at;
return json({...fixture,requested_departure_at:planned,departure:fixture.departure+shift,arrival:fixture.arrival+shift,
 legs:fixture.legs.map(leg=>({...leg,departure:leg.departure+shift,arrival:leg.arrival+shift}))});}if(u.pathname.startsWith('/api/explore/stops/'))return json(stops.find(s=>s.stop_id===u.pathname.split('/').pop())||stops[0]);if(u.pathname.startsWith('/api/'))return json({configured:false,reports:[],alerts:[],routes:[],stops:[],status:'unavailable'});return r.continue();});
await page.goto(base+'/#trip');await page.evaluate(()=>AyoI18n.ready);const es=lang==='es',t=(a,b)=>es?b:a;await page.locator('#planFrom').waitFor();assert.equal(await page.locator('#allowEstimatedWalking').isChecked(),false);assert.equal(await page.locator('#journeyDepartAt').isVisible(),false);await page.locator('#planJourney').click();assert.match(await page.locator('#journeyStatus').innerText(),es?/Elige ambos/:/Choose both/);await page.locator('#planJourney').scrollIntoViewIfNeeded();assert.ok(await page.locator('#planJourney').evaluate(n=>n.getBoundingClientRect().bottom<=document.querySelector('.app-nav').getBoundingClientRect().top));
const input=page.locator('#planFrom');await input.focus();await page.getByRole('button',{name:t('Enter Location Manually','Introducir ubicación manualmente'),exact:true}).click();await input.scrollIntoViewIfNeeded();const pos=await input.evaluate(n=>({y:scrollY,top:n.getBoundingClientRect().top}));for(const char of 'Wisconsin'){await input.pressSequentially(char);await page.clock.runFor(280);assert.equal(await input.evaluate(n=>n===document.activeElement),true);const p=await input.evaluate(n=>({y:scrollY,top:n.getBoundingClientRect().top}));assert.ok(Math.abs(p.y-pos.y)<2&&Math.abs(p.top-pos.top)<2,JSON.stringify({width,pos,p}));}await input.press('ArrowDown');await input.press('Enter');await page.locator('#planTo').fill('Airport');await page.clock.runFor(300);await page.locator('#planTo').press('ArrowDown');await page.locator('#planTo').press('Enter');await page.locator('#journeyTimeMode').selectOption('depart');await page.locator('#journeyDepartAt').fill('2026-11-10T13:00');const original=await page.locator('#journeyDepartAt').inputValue();await page.getByRole('button',{name:t('Swap From and To','Intercambiar origen y destino'),exact:true}).click();assert.equal(await page.locator('#planFrom').inputValue(),fixture.destination.name);assert.equal(await page.locator('#planTo').inputValue(),fixture.origin.name);assert.equal(await page.locator('#journeyDepartAt').inputValue(),original);await page.getByRole('button',{name:t('Swap From and To','Intercambiar origen y destino'),exact:true}).click();await page.locator('#journeyTimeMode').selectOption('arrive');assert.equal(await page.locator('#journeyDepartAt').isVisible(),false);await page.locator('#planJourney').click();assert.equal(calls.length,0);assert.match(await page.locator('#journeyStatus').innerText(),es?/no está disponible/:/not supported/);await page.locator('#journeyTimeMode').selectOption('depart');await page.locator('#planJourney').click();await page.locator('#journeyResults h3').waitFor();assert.equal(calls[0].depart_at,'2026-11-10T19:00:00.000Z');assert.equal(calls[0].walking,'0');assert.equal(calls[0].from,fixture.origin.stop_id);assert.equal(calls[0].to,fixture.destination.stop_id);
await page.locator('.journey-result-card>summary').click();await page.getByRole('link',{name:t('Walk to Bus Stop','Caminar a la parada'),exact:true}).waitFor();assert.equal(await page.getByRole('button',{name:t('Start My Journey · unavailable','Iniciar mi viaje · no disponible'),exact:true}).isDisabled(),true);const walk=new URL(await page.getByRole('link',{name:t('Walk to Bus Stop','Caminar a la parada'),exact:true}).getAttribute('href'));assert.equal(walk.searchParams.get('travelmode'),'walking');await page.getByRole('button',{name:t('Show journey map','Ver mapa del viaje'),exact:true}).click();await page.locator('.journey-context-map').waitFor();assert.equal(await page.locator('.journey-context-map .leaflet-control-attribution').count(),1);await page.evaluate(()=>scrollTo(0,document.documentElement.scrollHeight));assert.ok(await page.locator('.journey-context-map').evaluate(n=>n.getBoundingClientRect().bottom<=document.querySelector('.journey-submit-dock').getBoundingClientRect().top));assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
// Existing Home coordinates are reused; no GPS permission call is needed.
await page.evaluate(()=>{state.selectedLocation={latitude:43,longitude:-88,name:'Verified Home selection',kind:'manual'};});await page.locator('#planFrom').fill('');await page.locator('.journey-locate').first().click();await page.locator('#planFrom-list [role=option]').first().waitFor();assert.equal(await page.evaluate(()=>gpsCalls),0);await page.locator('#planFrom-list [role=option]').first().click();
// Configured geocoding verifies a point and asks for a boarding platform, never guesses one.
await page.evaluate(()=>{
 window.sharedPlaceQueries=[];
 AyoLocationSearch.registerProvider({id:'test-approved',approved:true,search:async query=>{
  sharedPlaceQueries.push(query);
  return [{kind:'place',name:'Verified place',latitude:43.02,longitude:-88}];
 }});
});
await page.locator('#planTo').fill('Mayfair');
await page.clock.runFor(350);
assert.deepEqual(await page.evaluate(()=>sharedPlaceQueries),[]);
await page.locator('.journey-place-search').last().click();
await page.waitForFunction(()=>sharedPlaceQueries.length===1);
assert.deepEqual(await page.evaluate(()=>sharedPlaceQueries),['Mayfair']);await page.locator('#planTo-list [role=option]').first().waitFor();await page.locator('#planTo-list [role=option]').first().click();await page.waitForFunction(()=>document.querySelector('#planTo-list [role=option]')?.textContent.includes('Stop')||document.querySelector('#planTo-list [role=option]')?.textContent.includes('Parada'));await page.locator('#planTo-list [role=option]').last().click();assert.match(await page.locator('#planTo').inputValue(),/Verified place/);assert.equal(await page.evaluate(()=>gpsCalls),0);
if (width === 390) {
 const navigations = [];
 await context.route('https://www.google.com/maps/dir/**', route => {
  assert.equal(route.request().headers().referer, undefined);
  navigations.push(new URL(route.request().url()));
  return route.fulfill({contentType:'text/html', body:'<title>Isolated navigation fixture</title>'});
 });
 const gps = {latitude:43.003741,longitude:-88.004292};
 await page.evaluate(point => {
  state.selectedLocation = null;
  Object.defineProperty(navigator,'geolocation',{configurable:true,value:{
   getCurrentPosition(ok){gpsCalls++;ok({coords:{...point,accuracy:10}});}
  }});
 },gps);
 for (const [source, point] of [['gps',gps],['address',{latitude:43.02,longitude:-88}]]) {
  await page.locator('#planFrom').fill(source === 'gps' ? '' : 'Synthetic address');
  if (source === 'gps') await page.locator('.journey-locate').first().click();
  else {
   const before = await page.evaluate(()=>sharedPlaceQueries.length);
   await page.clock.runFor(350);
   assert.equal(await page.evaluate(()=>sharedPlaceQueries.length),before);
   await page.locator('.journey-place-search').first().click();
   await page.locator('#planFrom-list [role=option]').filter({hasText:'Verified place'}).click();
  }
  await page.locator('#planFrom-list [role=option]').filter({hasText:fixture.origin.name}).click();
  await page.locator('#planJourney').click();
  await page.locator('.journey-result-card>summary').click();
  const link = page.getByRole('link',{name:t('Walk to Bus Stop','Caminar a la parada'),exact:true});
  const disclosure = page.locator('#journey-boarding-disclosure');
  assert.equal(await disclosure.isVisible(),true);
  assert.equal(await link.getAttribute('aria-describedby'),'journey-boarding-disclosure');
  assert.equal(await link.evaluate(el=>el.previousElementSibling.id),'journey-boarding-disclosure');
  assert.match(await disclosure.innerText(),es?/Google Maps.*coordenadas exactas.*GPS, dirección.*parada de subida/:/Google Maps.*precise coordinates.*GPS, address.*boarding stop/);
  assert.equal(navigations.length,source === 'gps' ? 0 : 1);
  const popupPromise = context.waitForEvent('page');
  await link.click();
  const popup = await popupPromise;
  await popup.waitForLoadState('domcontentloaded');
  assert.equal(navigations.length,source === 'gps' ? 1 : 2);
  const url = navigations.at(-1);
  assert.equal(url.searchParams.get('origin'),`${point.latitude},${point.longitude}`);
  const boarding = fixture.legs.find(leg=>leg.type==='bus').from_stop;
  assert.equal(url.searchParams.get('destination'),`${boarding.latitude},${boarding.longitude}`);
  await popup.close();
 }
 assert.equal(await page.evaluate(()=>gpsCalls),1);
}
const axe=await new AxeBuilder({page}).withTags(['wcag2a','wcag2aa','wcag21aa']).analyze();assert.deepEqual(axe.violations.map(v=>({id:v.id,nodes:v.nodes.map(n=>n.target)})),[]);assert.deepEqual(errors,[]);if(width===390&&lang==='en')await page.screenshot({path:`/private/tmp/ayo-trip-${engine}.png`});console.log('PASS Trip',engine,lang,width,'stable typing, verified selections, Home reuse, swap, time/unsupported deadline, walks, details/map and accessibility');await context.close();}}finally{await browser.close();}}})().catch(e=>{console.error(e);process.exitCode=1;});
