const fs = require('fs'), vm = require('vm'), assert = require('assert');
// Optional argument: another copy of live_pilot.py to check.
const file=fs.readFileSync(process.argv[2]||__dirname+'/live_pilot.py','utf8');
const script=file.slice(file.indexOf('(async function(){'),file.indexOf('</script>"""'));
const TOTAL=3474;
async function run(validate, confirm, cents=TOTAL) {
  let handler, redirects=[], confirms=0, totalRead=false;
  // Like Stripe.js: confirm() throws unless the page has read the session total.
  // https://docs.stripe.com/js/custom_checkout/confirm
  const session=()=>({status:{type:'open'},total:{total:{minorUnitsAmount:cents,
    get amount(){totalRead=true;return '$'+(cents/100).toFixed(2);}}}});
  const btn={disabled:true}, notice={}, status={hidden:true}, orderTotal={},
    el={dataset:{return:'/shop/hat-order?token=test',total:String(TOTAL)}};
  const form={addEventListener:(name,fn)=>{handler=fn;}};
  const elements={'payment-element':el,pay:form,'pay-button':btn,notice,'check-payment-status':status,'order-total':orderTotal};
  const sdk={createPaymentElement:()=>({on:(event,fn)=>{fn();},mount:()=>{}}),
    loadActions:async()=>({type:'success',actions:{getSession:session,
      validateElements:async()=>validate==='valid'?{type:'success',session:session()}:validate,
      confirm:async(opt)=>{
        if(!totalRead)throw new Error('IntegrationError: session total was not displayed');
        confirms++;assert.equal(opt.redirect,'if_required');return confirm;}}})};
  await vm.runInNewContext(script,{console:{error(){}},document:{getElementById:id=>elements[id]},Stripe:()=>({initCheckoutElementsSdk:()=>sdk}),location:{replace:url=>redirects.push(url)}});
  await handler({preventDefault(){}});
  return {redirects,confirms,btn,notice,status,orderTotal};
}
(async()=> {
  let r=await run({type:'error',error:{message:'Missing card'}},null);
  assert.equal(r.confirms,0);assert.equal(r.redirects.length,0);assert.equal(r.notice.textContent,'Missing card');
  r=await run('valid',{type:'error',error:{message:'Declined'}});
  assert.equal(r.confirms,1);assert.equal(r.redirects.length,0);assert.equal(r.btn.disabled,false);
  r=await run('valid',{type:'success',session:{status:{type:'open'}}});
  assert.equal(r.redirects.length,0);assert.equal(r.status.hidden,false);
  r=await run('valid',{type:'success',session:{status:{type:'complete',paymentStatus:'paid'}}});
  assert.equal(r.confirms,1);assert.equal(r.redirects.length,1);assert.equal(r.btn.disabled,true);
  assert.equal(r.orderTotal.textContent,'$34.74');assert.equal(r.btn.textContent,'Pay $34.74');
  r=await run('valid',{type:'unknown'});assert.equal(r.redirects.length,0);
  // A Stripe total that differs from the server-verified total is never payable.
  r=await run('valid',{type:'success',session:{status:{type:'complete'}}},TOTAL+1);
  assert.equal(r.confirms,0);assert.equal(r.btn.disabled,true);assert.equal(r.redirects.length,0);
  console.log('6 browser payment-state regression cases passed');
})().catch(e=>{console.error(e);process.exit(1)});
