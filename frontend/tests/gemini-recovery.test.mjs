import test from 'node:test';
import assert from 'node:assert/strict';
import {geminiDetail, GeminiRequestError, geminiRead} from '../src/gemini-connection-errors.ts';
globalThis.window = globalThis;
test('error fields are allowlisted, upstream text and secrets never rendered', () => {
  const e = new GeminiRequestError(409, {code:'confirmation_pending',message:'access_token SECRET',diagnostic:'SECRET'}, 'Google authorization start');
  assert.match(e.message,/original SIGMA window/); assert.doesNotMatch(e.message,/SECRET|access_token/);
  assert.deepEqual(geminiDetail({code:'SECRET',diagnostic:'SECRET'}), {code:'', diagnostic:undefined});
  assert.equal(geminiDetail({code:'busy',diagnostic:'project IAM: HTTP 403'}).diagnostic,'project IAM: HTTP 403');
});
test('only proven busy read is retried; conflicts and failures are not', async () => {
  let count=0;
  const value=await geminiRead(async()=> {if(++count===1)throw new GeminiRequestError(409,{code:'busy'},'callback'); return 'ready';},new AbortController().signal);
  assert.equal(value,'ready'); assert.equal(count,2);
  for(const code of ['confirmation_pending','operation_conflict','operation_limit']) {
    count=0;
    await assert.rejects(()=>geminiRead(async()=>{count++;throw new GeminiRequestError(409,{code},'start');},new AbortController().signal));
    assert.equal(count,1);
  }
});
test('wait cancellation stops retry; exhausted busy has a finite bound', async()=> {
  let count=0;const controller=new AbortController();
  const work=geminiRead(async()=>{count++;throw new GeminiRequestError(409,{code:'busy'},'callback');},controller.signal);
  controller.abort(); await assert.rejects(work,{name:'AbortError'});assert.equal(count,1);
  const timer=window.setTimeout;window.setTimeout=(fn)=>timer(fn,0);
  try {count=0;await assert.rejects(()=>geminiRead(async()=>{count++;throw new GeminiRequestError(409,{code:'busy'},'callback');},new AbortController().signal));assert.equal(count,6);}finally{window.setTimeout=timer;}
});
