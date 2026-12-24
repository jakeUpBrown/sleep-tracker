// Pi Sleep Log: wake-up screen. The Pi loads it shortly before the ramp's first step; the boot logger keeps recording underneath.
// Only the button stops it: touch is ignored so rolling onto the screen can't silence it.
var BUZZ_EVERY=30000,GIVE_UP=600000,STEP=60000;
// The ramp: one pulse a minute as [motor duty, ms], the last at the alarm time. Chosen by feel (owner, December 2026).
// It drives the motor pin itself: Bangle.buzz() can't go below 40% duty, and its strengths all felt the same.
var RAMP=[[0.3,400],[0.3,1000],[0.7,500],[1,150],[1,400],[1,1000]];
var S=require("Storage");
var now=Date.now(),lead=(RAMP.length-1)*STEP;
// The logger's "alarm" command leaves the alarm time here, and skips the load while PLA is that time:
// a re-send must not restart the ramp, but an alarm that moved must.
var PLA=(S.readJSON("pilog.alarm.json",1)||{}).at||1;
// Without a believable time the alarm is now
var at=PLA*1000,timed=at>now-GIVE_UP&&at<=now+lead+2*STEP;
if(!timed)at=now;
var done=false,busy=0,buzzer,ticker,T={};
function time12(){
  var d=new Date(),h=d.getHours(),m=d.getMinutes();
  return ((h+11)%12+1)+":"+(m<10?"0":"")+m+(h<12?" AM":" PM");
}
function draw(){
  g.reset().clear().setFontAlign(0,0);
  g.setFont("Vector",36).drawString("Wake up",88,60);
  g.setFont("Vector",28).drawString(time12(),88,110);
  g.setFont("6x8",2).drawString("press button",88,158);
}
// A timeout is forgotten as it fires: ids are reused, so clearing a spent one could stop someone else's timer
function later(f,ms){
  var id=setTimeout(function(){delete T[id];f();},ms);
  T[id]=1;
}
function pulse(p){
  if(done)return;
  analogWrite(D19,p[0],{freq:1000});
  later(function(){digitalWrite(D19,0);},p[1]);
}
// A load() from outside (the Pi's "stop") drops our timers, and would leave a pulse running
E.on("kill",function(){digitalWrite(D19,0);});
// Three 400 ms buzzes, 300 ms apart. busy stops patterns overlapping, and is
// forgotten after 10 s so a buzz promise that never settles can't silence the alarm.
function buzz3(){
  if(done||Date.now()-busy<10000)return;
  busy=Date.now();
  var left=3;
  function next(){
    if(done)return;
    Bangle.buzz(400).then(function(){
      if(--left>0)later(next,300);else busy=0;
    });
  }
  next();
}
// Clear only our own timers: clearInterval() with no id would also stop the boot logger
function leave(ms){
  done=true;
  for(var id in T)try{clearTimeout(+id);}catch(e){}
  [buzzer,ticker].forEach(function(id){if(id!==undefined)try{clearInterval(id);}catch(e){}});
  digitalWrite(D19,0);
  Bangle.setLCDTimeout((S.readJSON("setting.json",1)||{}).timeout||10);
  setTimeout(function(){load();},ms);
}
function awake(t){
  if(NRF.getSecurityStatus().connected)Bluetooth.println("PL,AWAKE,"+t);
}
function stop(){
  if(done)return;
  var t=Math.round(Date.now()/1000);
  // Kept so a press the Pi missed (Bluetooth down, or a re-send already on its way) is reported on the next load
  // A full Storage must not stop the button working
  try{S.writeJSON("pilog.awake.json",{t:t,at:timed?PLA:0});}catch(e){}
  awake(t);
  g.reset().clear().setFontAlign(0,0).setFont("Vector",32).drawString("Good\nmorning",88,88);
  leave(600);
}
function start(){
  Bangle.setLCDPower(1);
  Bangle.setLCDTimeout(0);
  draw();
  ticker=setInterval(draw,10000);
  // Loaded part-way through, the ramp picks up at the step that is due next
  RAMP.forEach(function(p,k){
    var due=at-(RAMP.length-1-k)*STEP-now;
    if(due>=0)later(function(){pulse(p);},due);
  });
  if(at<now)buzz3();
  later(function(){buzzer=setInterval(buzz3,BUZZ_EVERY);},Math.max(0,at-now));
  later(function(){leave(0);},at+GIVE_UP-now);
  Bangle.setUI({mode:"custom",btn:stop});
}
// Already pressed for this alarm (with no alarm time: in the last GIVE_UP): tell the Pi again instead of buzzing.
// A press for another alarm must not count: the Pi ignores it too, and would wait for a buzz that never comes.
var P=S.readJSON("pilog.awake.json",1)||{},age=now/1000-P.t;
if(timed?P.at===PLA:age>-60&&age<GIVE_UP/1000){
  done=true;
  awake(P.t);
  setTimeout(function(){load();},500);
}else start();
