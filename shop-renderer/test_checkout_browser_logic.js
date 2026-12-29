const fs = require('fs'), vm = require('vm'), assert = require('assert');
const file=fs.readFileSync(__dirname+'/live_pilot.py','utf8');
const script=file.slice(file.indexOf('(async function(){'),file.indexOf('</script>"""'));
async function run(validate, confirm) {
  let handler, redirects=[], confirms=0;
  const btn={disabled:true}, notice={}, status={hidden:true}, el={dataset:{return:'/shop/hat-order?token=test'}};
  const form={addEventListener:(name,fn)=>{handler=fn;}};
  const elements={'payment-element':el,pay:form,'pay-button':btn,notice,'check-payment-status':status};
  const sdk={createPaymentElement:()=>({on:(event,fn)=>{fn();},mount:()=>{}}),
    loadActions:async()=>({type:'success',actions:{validateElements:async()=>validate,confirm:async(opt)=>{confirms++;assert.equal(opt.redirect,'if_required');return confirm;}}})};
  await vm.runInNewContext(script,{document:{getElementById:id=>elements[id]},Stripe:()=>({initCheckoutElementsSdk:()=>sdk}),location:{replace:url=>redirects.push(url)}});
  await handler({preventDefault(){}});
  return {redirects,confirms,btn,notice,status};
}
(async()=> {
  const v={type:'success',session:{status:{type:'open'}}};
  let r=await run({type:'error',error:{message:'Missing card'}},null);
  assert.equal(r.confirms,0);assert.equal(r.redirects.length,0);assert.equal(r.notice.textContent,'Missing card');
  r=await run(v,{type:'error',error:{message:'Declined'}});
  assert.equal(r.confirms,1);assert.equal(r.redirects.length,0);assert.equal(r.btn.disabled,false);
  r=await run(v,{type:'success',session:{status:{type:'open'}}});
  assert.equal(r.redirects.length,0);assert.equal(r.status.hidden,false);
  r=await run(v,{type:'success',session:{status:{type:'complete',paymentStatus:'paid'}}});
  assert.equal(r.redirects.length,1);assert.equal(r.btn.disabled,true);
  r=await run(v,{type:'unknown'});assert.equal(r.redirects.length,0);
  console.log('5 browser payment-state regression cases passed');
})().catch(e=>{console.error(e);process.exit(1)});
