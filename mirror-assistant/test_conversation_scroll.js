/* Real Chromium layout regression: streaming captions, manual reading and reset. */
const {chromium} = require('/home/pi/MagicMirror/node_modules/playwright');
const fs = require('fs');
const assert = require('assert');
(async () => {
  const browser = await chromium.launch({executablePath:'/usr/bin/chromium-browser', headless:true, args:['--no-sandbox','--disable-dev-shm-usage']});
  try {
    const page = await browser.newPage({viewport:{width:1080,height:1920}});
    await page.setContent('<body style="background:black"><div class="MMM-SiriWaveLine"><div class="mirror-voice-surface"><div id="exchange"></div></div></div></body>');
    await page.addStyleTag({content:fs.readFileSync('/home/pi/MagicMirror/modules/MMM-SiriWaveLine/MMM-SiriWaveLine.css','utf8')});
    await page.addScriptTag({path:'/home/pi/MagicMirror/modules/MMM-SiriWaveLine/scene_renderer.js'});
    await page.evaluate(() => { window.view = new window.MirrorConversationView(document.getElementById('exchange')); });
    const frame = () => page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    for (let count=1; count<=45; count++) {
      await page.evaluate(count => window.view.update({user:'Förklara utförligt hur en regnbåge uppstår.',assistant:Array.from({length:count},(_,i)=>`Rad ${i+1}: Ljuset bryts och reflekteras i vattendropparna.`).join('\n'),active:true,state:'speaking'}),count);
      await frame();
    }
    const metrics = () => page.evaluate(() => {const body=window.view.assistant.body;return {top:body.scrollTop,height:body.clientHeight,total:body.scrollHeight,clamp:getComputedStyle(body).webkitLineClamp,following:window.view.followAnswer};});
    let result=await metrics();
    assert(result.total>result.height*2,JSON.stringify(result));
    assert(result.top>0 && result.total-result.height-result.top<3,JSON.stringify(result));
    assert.equal(result.clamp,'none');
    await page.screenshot({path:'/home/pi/mirror-assistant/backups/conversation-repairs-20261104-202048/long-answer-browser.png'});
    await page.evaluate(() => {window.view.assistant.body.scrollTop=0;window.view.assistant.body.dispatchEvent(new Event('scroll'));});
    await page.evaluate(() => window.view.update({assistant:window.view.assistantText+'\nEn ny mening medan du läser ovanför.'}));
    await frame();result=await metrics();assert.equal(result.top,0);assert.equal(result.following,false);
    await page.evaluate(() => {const body=window.view.assistant.body;body.scrollTop=body.scrollHeight;body.dispatchEvent(new Event('scroll'));});
    await page.evaluate(() => window.view.update({assistant:window.view.assistantText+'\nDen senaste talade meningen syns här.'}));
    await frame();result=await metrics();assert(result.total-result.height-result.top<3,JSON.stringify(result));
    await page.evaluate(() => window.view.update({user:'En ny fråga',assistant:'Ett kort nytt svar.',active:true,state:'speaking'}));
    await frame();result=await metrics();assert.equal(result.top,0);assert.equal(result.following,true);
    await page.evaluate(() => window.view.update({user:'',assistant:'',active:false,state:'idle'}));
    assert(await page.locator('#exchange').isHidden());
    console.log('PASS: long streamed answer follows the spoken tail, manual scrolling pauses/resumes, new question resets, idle clears.');
  } finally {await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
