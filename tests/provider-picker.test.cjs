const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const source = fs.readFileSync('src/static/providers.js', 'utf8');
const markup = fs.readFileSync('src/static/index.html', 'utf8');
const ids = new Set([...markup.matchAll(/\bid="([^"]+)"/g)].map(match => match[1]));

function workspace(requestCatalog, kept = {}) {
  const elements = new Map();
  function $(id) {
    assert.ok(ids.has(id), `Provider UI references missing HTML element: ${id}`);
    if (!elements.has(id)) {
      let html = '';
      const element = {value:'', textContent:'', disabled:false, hidden:false, dataset:{}, handlers:{},
        addEventListener(type, handler) {this.handlers[type] = handler;}, close() {}, setAttribute() {}, focus() {},
        get innerHTML() {return html;},
        set innerHTML(value) {html=value; if(id==='modelSelect') this.value = value.match(/value="([^"]*)"/)?.[1] || '';}};
      elements.set(id, element);
    }
    return elements.get(id);
  }
  const state = {provider:'groq', model:'', connections:{groq:{key:'test-key'}}, providers:{groq:{name:'Groq', configured_in_backend:false},openai:{name:'OpenAI', configured_in_backend:false}}};
  const window = {NoevraControls:{sync(){}},NoevraWorkspace:{openSettings(){},keepProvider(id){kept.provider=id;}}};
  vm.runInNewContext(source, {window,state,$,read:key=>kept[key]||{},write:(key,value)=>{kept[key]=value;},esc:s=>String(s),shortModel:s=>s,notify(){},openDialog(){},openModelSettings(){},location:{protocol:'http:',hostname:'127.0.0.1'},request:(url,options)=>url.includes('capabilities')?Promise.resolve({}):requestCatalog(url, options)});
  window.NoevraProviders.init();
  return {api:window.NoevraProviders,state,$};
}
const settle = () => new Promise(resolve => setImmediate(resolve));

test('connecting discovers live models and keeps the chosen one', async () => {
  const w = workspace(async (_url, options) => {assert.equal(JSON.parse(options.body).api_key,'test-key');return {models:[{id:'model-a',name:'First'},{id:'model-b',name:'Second'}]};});
  w.api.selectProvider('groq'); await settle();
  assert.equal(w.state.model,'model-a');
  w.$('modelSelect').value='model-b';
  w.api.selectModel();
  assert.equal(w.state.model,'model-a');
  w.api.selectModel(true);
  assert.equal(w.state.model,'model-b');
});

test('a chosen model is remembered for the next visit, but not when it is gone', async () => {
  const models = [{id:'model-a',name:'First'},{id:'model-b',name:'Second'}], kept = {};
  const first = workspace(async () => ({models}), kept);
  first.api.selectProvider('groq'); await settle();
  first.$('modelSelect').value='model-b'; first.api.selectModel(true);
  const second = workspace(async () => ({models}), kept);
  second.api.selectProvider('groq'); await settle();
  assert.equal(second.state.model,'model-b');
  const third = workspace(async () => ({models:[models[0]]}), kept);
  third.api.selectProvider('groq'); await settle();
  assert.equal(third.state.model,'model-a');
  assert.ok(!JSON.stringify(kept).includes('test-key'));
});

test('failed refresh removes a previously discovered selection', async () => {
  let fail = false;
  const w = workspace(async () => {if(fail) throw new Error('Permission revoked');return {models:[{id:'first',name:'First'}]};});
  w.api.selectProvider('groq'); await settle();
  assert.equal(w.state.model,'first');
  fail=true; w.$('manageConnectionBtn').handlers.click(); await w.$('keyConnection').handlers.submit({preventDefault(){}}); await settle();
  assert.equal(w.state.model,'');
  assert.equal(w.$('modelSelect').disabled,true);
  assert.equal(w.$('catalogStatus').textContent,'Permission revoked');
});

test('late provider responses do not replace another provider model', async () => {
  let finish;
  const w = workspace(() => new Promise(resolve=>finish=resolve));
  w.api.selectProvider('groq');
  w.api.selectProvider('openai');
  finish({models:[{id:'groq-model',name:'Groq model'}]}); await settle();
  assert.equal(w.state.provider,'openai');
  assert.equal(w.state.model,'');
});

test('a plan connects through its program, without a key', async () => {
  let body;
  const w = workspace(async (_url, options) => {body = JSON.parse(options.body); return {plan:'Claude Pro', models:[{id:'claude-sonnet-5-6',name:'Claude Sonnet 5.6'}]};});
  w.state.providers.claude_code = {name:'Claude Code', configured_in_backend:true, account:{plan:'Claude plan', allowed:true, sign_in:'claude auth login', install:'#', docs:'#'}};
  w.api.checkAccounts(); await settle();
  assert.equal(body.api_key, null);
  const list = w.$('providerConnections').innerHTML;
  assert.match(list, /Connected with your Claude Pro/);
  assert.ok(list.indexOf('Claude Code') < list.indexOf('Groq'));
  w.api.selectProvider('claude_code');
  assert.equal(w.state.model, 'claude-sonnet-5-6');
});

test('connecting with a key goes straight to choosing a model, and only usable providers are offered', async () => {
  const kept = {};
  const w = workspace(async (url) => {if(url.includes('openai')) return {models:[{id:'gpt-x',name:'GPT X'}]}; throw new Error('Refused');}, kept);
  w.api.selectProvider('groq'); await settle();
  assert.ok(!w.$('providerSelect').innerHTML.includes('OpenAI'));
  w.$('providerConnections').handlers.click({target:{closest:()=>({dataset:{connectProvider:'openai'}})}});
  w.$('connectionDialog').open = true;
  await w.$('keyConnection').handlers.submit({preventDefault(){}}); await settle();
  assert.equal(w.$('connectionStatus').textContent, 'Paste a key first.');
  w.$('apiKeyInput').value = 'k';
  await w.$('keyConnection').handlers.submit({preventDefault(){}}); await settle();
  assert.equal(w.state.provider, 'openai');
  assert.equal(w.state.model, 'gpt-x');
  assert.equal(kept.provider, 'openai');
  assert.ok(w.$('providerSelect').innerHTML.includes('OpenAI'));
});

test('publisher prefixes are left out of names, identical names are told apart, and an old choice finds its version', async () => {
  const models = [{id:'qwen/q-1',name:'Qwen/Q-1'},{id:'a/same',name:'Same'},{id:'b/same',name:'Same'}];
  const w = workspace(async () => ({models}));
  w.api.selectProvider('groq'); await settle();
  const list = w.$('modelSelect').innerHTML;
  assert.ok(list.includes('>Q-1<') && list.includes('>Same (a/same)<') && list.includes('>Same (b/same)<'));
  const old = workspace(async () => ({models:[{id:'claude-opus-5-6',name:'Claude Opus 5.6'},{id:'claude-haiku-5-5',name:'Claude Haiku 5.5'}]}), {models:{groq:'haiku'}});
  old.api.selectProvider('groq'); await settle();
  assert.equal(old.state.model, 'claude-haiku-5-5');
});
