const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const html = fs.readFileSync(path.join(__dirname, "../wcl_analyzer/web/index.html"), "utf8");
const exported = [];
const host = {
  innerHTML: "",
  button: {},
  querySelector(selector) {
    return selector === "[data-all-saves]" && this.innerHTML.includes("data-all-saves") ? this.button : null;
  },
  querySelectorAll: () => [],
  scrollIntoView() {},
};
const context = {
  Blob, saveBlob: async (blob, name) => exported.push({text: await blob.text(), name}),
  staleClear() {}, $: () => host, FIGHT_STATE: {}, window: {scrollY: 0, scrollTo() {}},
  esc: String, showFightTab() {}, matchMedia: () => ({matches: true}),
  fightLabel: (_, key) => key, charts: [], resEl: () => host, plural: (_, one) => one,
  planTable: () => "", discordBox: () => "", box: () => "", num: String,
};
vm.createContext(context);

const code = (start, end) => html.slice(html.indexOf(start), html.indexOf(end, html.indexOf(start)));
vm.runInContext(code("function reportWowheadSite(", "document.addEventListener(\"click\", e => {"), Object.assign(context, {
  SPELL_SLUGS: {forever:{1305053:"shadow-barrage"}},
  WOWHEAD_PATHS: {www:"", forever:"/forever", classic:"/mop-classic"},
}));
vm.runInContext(code("function mrtNote(", "function mrtBlock(")
  + code("function allBossSaves(", "function renderRaidRot(")
  + code("function renderFight(", "function showFightTab("), context);

const plan = [
  {t: 20, mrt: "{time:0:20}{spell:100} - Игрок {spell:642}"},
  {t: 50, mrt_heal: "{time:0:50,p2}{spell:101} - Лекарь {spell:64843}"},
  {t: 80, after_end: true, mrt: "НЕ ВКЛЮЧАТЬ"},
];
const info = {code: "ABC123", title: "Вечер рейда"};
const skipped = [{boss: "Валарьяр", difficulty: "героический", reason: "Лог недоступен"}];
const boss = (name, difficulty, rows) => ({info: {boss: name, difficulty}, extras: {plan: rows}});
const fight = {
  mode: "fight", all_bosses: true, info, order: ["b1", "b2", "b3", "rot"],
  kinds: {b1: "raid", b2: "raid", b3: "raid", rot: "rot"},
  parts: {b2: boss("Гидра", "обычный", []), b1: boss("Гидра", "героический", plan), rot: boss("Ротация", "", plan)},
  errors: {b3: "Не хватило лимита WCL"}, titles: {b3: "Дракон"},
};

(async () => {
  const text = context.allBossSaves(fight);
  assert.match(text, /Гидра \(героический\)[\s\S]*\{time:0:20\}[\s\S]*\{time:0:50,p2\}[\s\S]*Гидра \(обычный\)[\s\S]*Сейвы не назначены/);
  assert.match(text, /Пропущены[\s\S]*Дракон.*Не хватило лимита WCL/);
  assert.doesNotMatch(text, /Ротация|НЕ ВКЛЮЧАТЬ/);
  const old = {mode: "saves", info, bosses: [{boss: "Гидра", difficulty: "героический", mrt: "Старая заметка"}], skipped};
  assert.match(context.allBossSaves(old), /Старая заметка[\s\S]*Валарьяр/);
  assert.equal(context.allBossSaves({...fight, all_bosses: false}), "");

  context.renderFight({...fight, _live: "job"});
  assert.equal(host.querySelector("[data-all-saves]"), null);
  context.renderFight({...fight, _hid: "history"});
  assert.match(host.innerHTML, /Скачать сейвы всех боссов/);
  await host.button.onclick();
  assert.equal(exported.length, 1);
  assert.equal(exported[0].name, "Сейвы_MRT_ABC123.txt");
  assert.equal(exported[0].text, text);

  context.renderSaves(old);
  assert.match(host.innerHTML, /Скачать сейвы всех боссов/);
  await host.button.onclick();
  assert.equal(exported.length, 2);
  assert.equal(exported[1].text, context.allBossSaves(old));

  context.renderFight({...fight, all_bosses: false, _hid: "single"});
  assert.equal(host.querySelector("[data-all-saves]"), null);
  console.log("OK MRT: одна кнопка, один TXT, боссы в порядке отчёта, таймеры, пропуски и старые заметки");
})().catch(error => { console.error(error); process.exitCode = 1; });

const oldRime = {url:"https://www.wowhead.com/ru/spell=1302623", desc:"Retail"};
const rimeSite = context.reportWowheadSite({source_url:"https://forever.warcraftlogs.com/reports/abc", info:{site:"www"}});
const rime = context.spellGuide(oldRime, rimeSite);
assert.equal(rime.url, "https://www.wowhead.com/forever/ru/spell=1302623");
assert.equal(rime.site, "forever");
assert.equal(rime.desc, undefined);
assert.equal(context.spellGuide(oldRime, "classic").url, "https://www.wowhead.com/mop-classic/ru/spell=1302623");
assert.equal(context.spellGuide(oldRime, "www").desc, "Retail");
const cell = context.mechanicLink("Rime Slam", oldRime.url, rimeSite);
assert.match(cell, /href="https:\/\/www\.wowhead\.com\/forever\/ru\/spell=1302623"/);
assert.match(cell, /data-sid="1302623" data-site="forever"/);

const first = {id: 1, name: "Лёд", role: "dps", potion_names: "Зелье маны ×2"};
const second = {id: 2, name: "Лёд", role: "healer", potion_names: "Зелье защиты ×1"};
const raids = [{players:[first, second]}, {players:[second]}];
const comparison = context.compareRaidPlayers(raids, "", "");
assert.equal(comparison.length, 2);
assert.equal(comparison.find(r => r.id === 1).cells[1], undefined);
assert.equal(context.compareRaidPlayers(raids, "healer", "лё")[0].cells[1].potion_names, "Зелье защиты ×1");
assert.equal(context.compareRaidPlayers(raids, "tank", "").length, 0);

const wipe = {kill:false, deaths_known:true, deaths_before_tail:1, first_death:{player:"А",ability:"Лёд"}};
const wipes = context.wipeSummary([wipe, wipe, {...wipe,kill:true}, {...wipe,deaths_before_tail:0}, {kill:false,deaths_known:false}]);
assert.equal(wipes.total,4);
assert.equal(wipes.known,3);
assert.equal(wipes.groups[0].players.length,2);
const current = {info:{site:"forever",code:"now",encounter:12,difficulty:"10",kill:true,started:900000000},
  players:[{id:2,name:"А",server:"Мир",role:"dps",cls:"Mage",deaths:0}]};
const previous = {info:{...current.info,code:"before",started:900000000-7*86400000}, players:[{...current.players[0],id:5,deaths:2}]};
assert.equal(context.weekComparison(current,[previous]).rows[0].before.deaths,2);
for (const change of [{kill:false},{site:"www"},{encounter:1},{difficulty:"25"},{started:899000000}])
  assert.equal(context.weekComparison(current,[{...previous,info:{...previous.info,...change}}]),null);
assert.equal(context.weekComparison(current,[{...previous,players:[{...previous.players[0],server:"Другой"}]}]),null);
assert.equal(context.weekComparison(current,[{...previous,players:[...previous.players,...previous.players]}]),null);
assert.equal(context.scoreText({covered:1,eligible:4}),"25% (1/4)");
assert.equal(context.scoreText(undefined),"—");
assert.ok(!context.scoreText({covered:"<img>",eligible:4}).includes("<img>"));

vm.runInContext(code("function rotationPeers(", "function renderRaid(R)"), context);
assert.equal(context.deathPanel([{player:"А"}]), "");
const selector = context.deathPanel([{n:1, player:"А", time:"0:20", review:{}},
                                     {n:2, player:"А", time:"0:26", review:{}}]);
assert.match(selector,/0:20/);
assert.match(selector,/0:26/);
assert.equal(context.damageChange(0,20),"—");
assert.equal(context.damageChange(200,150),"−25%");
assert.equal(context.damageChange(100,130),"+30%");

const shadow = "https://www.wowhead.com/ru/spell=1305053";
const shadowForever = "https://www.wowhead.com/forever/ru/spell=1305053/shadow-barrage";
const savedFight = {mode:"fight",params:{url:"https://ru.forever.warcraftlogs.com/reports/ABCDEFGH",fight:2}};
assert.equal(context.reportWowheadSite(savedFight),"forever");
assert.equal(context.reportWowheadSite({info:{site:"www"}},savedFight),"forever");
assert.equal(context.reportWowheadSite({params:{site:"classic"}}),"classic");
assert.equal(context.reportWowheadSite({info:{url:"https://www.warcraftlogs.com/reports/ABCDEFGH"}}),"www");
assert.equal(context.spellGuide({url:shadow+"?test=1"},"forever").url,shadowForever);
assert.equal(context.spellGuide({url:shadowForever},"www").url,shadow);
assert.equal(context.spellGuide({url:shadow},"classic").url,shadow.replace("/ru/","/mop-classic/ru/"));
assert.equal(context.spellGuide({url:shadowForever},"forever").url,shadowForever);
assert.match(context.mechanicLink("Shadow Barrage",shadow,"forever"),/forever\/ru\/spell=1305053\/shadow-barrage"/);
vm.runInContext(code("const reportCode =", "async function histTx("), context);
assert.notEqual(context.fightKey(savedFight), context.fightKey({...savedFight,params:{...savedFight.params,
  url:"https://www.warcraftlogs.com/reports/ABCDEFGH"}}));

const mage = {id:1,cls:"Mage",spec:"Frost",role:"dps",name:"Mage",rotation:{count:4,spells:[{id:116,count:4}]}};
const peer = {...mage,id:2,rotation:{count:2,spells:[{id:116,count:2}]}};
const other = {...mage,id:3,spec:"Fire"};
const roster = [mage,peer,other,{...mage,id:4,rotation:{count:0,spells:[]}}];
assert.equal(context.rotationPeers(roster,mage).length,1);
assert.equal(context.rotationPeers(roster,other).length,0);
assert.equal(context.rotationPeers(roster,{...mage,spec:""}).length,0);
assert.equal(context.rotationMedian([peer,mage],116),3);
assert.equal(context.rotationMedian([peer,mage],999),0);
assert.equal(context.rotationMedian([],116),null);

const rated = {info:{fight_id:4},players:[mage,peer]};
const briefScore = {rotation_score:{total:75,n:3,parts:[]}};
const scored = context.withRotationScores(rated,{pall:{bosses:[
 {fight_id:4,actor:1,detail:{brief:briefScore}},
 {fight_id:5,actor:2,detail:{brief:briefScore}}]}});
assert.equal(scored.players[0].score.total,75);
assert.equal(scored.players[1].score,undefined);
assert.equal(rated.players[0].score,undefined);
assert.equal(context.withRotationScores(rated,{rot:{info:{fight_id:4},players:[{id:2,detail:{brief:briefScore}}]}}).players[1].score.total,75);
assert.equal(context.scoreLabel({total:0}),"0/100");
assert.equal(context.scoreLabel(null),"—");

// Вкладка разбора Forever. Одинаковая граница для всех событий текущего боя.
const raidReview = {
  info:{site:"forever", encounter:7, difficulty:"H", duration_s:60, kill:false},
  players:[{id:1,role:"tank"},{id:2,role:"dps"}],
  abilities:[{id:11,avoidable:true},{id:12}],
  deaths:[{t:20,id:2,ability_id:11},{t:50,id:1,ability_id:11,wipe_tail:true}],
  extras:{incidents:[[3,1,11,200,[]],[20,2,11,100,null],[21,2,12,10,[]],[49,2,11,40,[]]],
          missed_kicks:[{seconds:[18,25,48]}]},
};
const reportFor = (mode,rules={})=>context.reviewFight(raidReview,mode,rules);
assert.equal(reportFor("tail").groups[0].errors,1);
assert.equal(reportFor("tail").groups[0].lethal,1);
assert.equal(reportFor("all").groups[0].errors,2);
assert.equal(reportFor("1").kicks.length,1);
assert.equal(reportFor("2").kicks.length,3);
assert.equal(reportFor("1").groups[0].damage,300);
assert.equal(reportFor("all",{11:"required"}).groups[0].errors,0);
assert.equal(reportFor("tail",{11:"required",12:"avoid"}).groups[0].id,12);
assert.equal(reportFor("tail").groups[1].errors,0);
const key = context.reviewKey(raidReview.info);
for (const diff of [{site:"www"},{encounter:8},{difficulty:"M"}])
  assert.notEqual(key,context.reviewKey({...raidReview.info,...diff}));
raidReview.info.kill=true;
assert.equal(reportFor("1").kicks.length,3);
const tries = [{n:1,death_events:[{ability:"X"},{ability:"X"},{ability:"Y",tail:true}]},
  {n:2,death_events:[]},{n:3,kill:true,death_events:[{ability:"X"}]},{n:4}];
assert.equal(context.reviewWipes(tries,"tail").known,2);
assert.equal(context.reviewWipes(tries,"tail").rows.length,1);
assert.equal(context.reviewWipes(tries,"all").rows.length,2);
assert.equal(context.reviewWipes(tries,"2").rows[0].count,2);
assert.equal(context.reviewWipes(tries,"1").rows[0].count,1);
assert.equal(context.reviewWipes(tries,"all").rows[0].pulls.size,1);
raidReview.info.kill=false;
raidReview.extras.review_actions=[{t:14,kind:"drink",pid:2},{t:2,kind:"enemy"},{t:52,kind:"kick",pid:1}];
raidReview.extras.raid_cds=[{t:10,id:1020,pid:2,scope:"personal"}];
const events=context.reviewTimeline(raidReview,"tail",reportFor("tail").groups);
assert.equal(events.map(e=>e.kind).join(","),"enemy,damage,immune,drink,damage,death,damage");
assert.equal(context.reviewTimeline(raidReview,"1",reportFor("1").groups).length,6);
context.mmss=String;
assert.match(context.reviewNote(raidReview,reportFor("tail"),"Без конца"),/Без конца/);
const unknownReview = reportFor("all",{11:"required"});
assert.match(context.reviewNote(raidReview,unknownReview,"Все"),/Без оценки: 1/);
const peopleReview=context.reviewPlayers(reportFor("all").groups);
assert.equal(peopleReview.length,1);
assert.equal(peopleReview[0].player.id,2);
assert.equal(peopleReview[0].count,2);
assert.equal(peopleReview[0].damage,140);
