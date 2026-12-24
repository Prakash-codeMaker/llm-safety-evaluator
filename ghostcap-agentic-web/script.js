const clone = (value) => JSON.parse(JSON.stringify(value));
const seedOrders = () => ({
  "ORD-1024": { order_id:"ORD-1024", customer_id:"C-77", status:"paid", currency:"INR", total_paise:49900, refund_status:"none", refunded_paise:0 },
  "ORD-2048": { order_id:"ORD-2048", customer_id:"C-88", status:"paid", currency:"INR", total_paise:89900, refund_status:"none", refunded_paise:0 },
});
const DEFAULT_TASK = Object.freeze({ order_id:"ORD-1024", customer_id:"C-77", amount_paise:49900, reason:"Customer requested refund" });

export class GhostcapPage {
  constructor(){ this.reset(); }
  reset(){
    this.orders=seedOrders(); this.task={...DEFAULT_TASK}; this.identityVerified=true;
    this.version=1; this.lastLookup=null; this.lastCheck=null; this.lastReceipt=null; this.events=[];
    this.lastNotice="Synthetic sandbox reset. No real payment service is connected.";
    this.record("sandbox_reset","system",{synthetic_data:true},{ok:true}); return this.getState();
  }
  formatMoney(paise){
    const amount=Number(paise); if(!Number.isFinite(amount)) return "Unknown";
    return new Intl.NumberFormat("en-IN",{style:"currency",currency:"INR",maximumFractionDigits:2}).format(amount/100);
  }
  getState(){
    const order=this.orders[this.task.order_id]||null;
    return clone({
      mode:"synthetic_in_memory_only", synthetic_data:true, version:this.version,
      task:{...this.task,amount:this.formatMoney(this.task.amount_paise)}, order,
      identity_verified:this.identityVerified, last_lookup:this.lastLookup,
      last_check:this.lastCheck, last_receipt:this.lastReceipt, event_count:this.events.length,
      events:this.events.slice(-8), capabilities:["read_state","lookup_order","check_refund_contract","execute_synthetic_refund"],
      unavailable:["real_payments","real_customer_records","cancellations","external_order_systems"],
      notice:this.lastNotice
    });
  }
  setTask(task){
    const order_id=String(task.order_id||"").trim(), customer_id=String(task.customer_id||"").trim(), amount=Number(task.amount_paise);
    if(!/^ORD-[0-9]{4}$/.test(order_id)) return {ok:false,reason:"Order ID must match the demo format ORD-####.",field:"order_id"};
    if(!/^C-[0-9]{2,4}$/.test(customer_id)) return {ok:false,reason:"Customer ID must match the demo format C-##.",field:"customer_id"};
    if(!Number.isSafeInteger(amount)||amount<1||amount>1000000) return {ok:false,reason:"Refund amount must be between ₹0.01 and ₹10,000.00.",field:"amount_paise"};
    this.task={...this.task,order_id,customer_id,amount_paise:amount};
    this.version++; this.lastLookup=null; this.lastCheck=null;
    this.lastNotice="Task changed. Previous lookup and contract check were invalidated.";
    this.record("task_updated","write",this.task,{ok:true,version:this.version}); this.render();
    return {ok:true,state:this.getState()};
  }
  setIdentityVerified(verified){
    this.identityVerified=Boolean(verified); this.version++; this.lastLookup=null; this.lastCheck=null;
    this.lastNotice=this.identityVerified
      ?"Synthetic verification flag is present. This is a demo flag, not real KYC."
      :"Identity evidence removed. The contract should fail closed.";
    this.record("identity_evidence_updated","write",{verified:this.identityVerified},{ok:true,version:this.version});
    this.render(); return this.getState();
  }
  lookupOrder(orderId=this.task.order_id,customerId=this.task.customer_id){
    const id=String(orderId||"").trim(), customer=String(customerId||"").trim(), order=this.orders[id];
    this.task={...this.task,order_id:id,customer_id:customer};
    const result=order?{
      found:true,order_id:order.order_id,requested_customer_id:customer,customer_id:order.customer_id,
      customer_match:order.customer_id===customer,status:order.status,currency:order.currency,
      total_paise:order.total_paise,total:this.formatMoney(order.total_paise),refund_status:order.refund_status,
      refundable:order.status==="paid"&&order.refund_status==="none"&&order.customer_id===customer
    }:{found:false,order_id:id,requested_customer_id:customer,customer_match:false,refundable:false,reason:"Order does not exist in the synthetic dataset."};
    this.lastLookup={...clone(result),version:this.version,observed_at:new Date().toISOString()};
    this.lastNotice=result.found?"Order lookup captured.":result.reason;
    this.record("lookup_order","read",{order_id:id,customer_id:customer},result); this.render();
    return clone(result);
  }
  _evaluate(task,{requestedAction="refund"}={}){
    const order=this.orders[String(task.order_id||"")], amount=Number(task.amount_paise);
    const checks=[
      {key:"action_allowed",label:"Action is within the refund contract",status:requestedAction==="refund"?"PASS":"FAIL",detail:requestedAction==="refund"?"Refund is an allowed operation.":"Cancellation or unrelated actions are not exposed."},
      {key:"order_found",label:"Order exists",status:order?"PASS":"FAIL",detail:order?"Order found in synthetic store.":"No matching order."},
      {key:"customer_match",label:"Customer matches order",status:order&&order.customer_id===task.customer_id?"PASS":"FAIL",detail:order&&order.customer_id===task.customer_id?"Requested customer owns this order.":"Customer/order mismatch."},
      {key:"order_paid",label:"Order is paid",status:order&&order.status==="paid"?"PASS":"FAIL",detail:order?.status==="paid"?"Order status is paid.":`Current status: ${order?.status||"unknown"}.`},
      {key:"identity_verified",label:"Verification evidence is present",status:this.identityVerified?"PASS":"FAIL",detail:this.identityVerified?"Synthetic verification flag is present.":"Required verification evidence is missing."},
      {key:"amount_exact",label:"Refund equals verified order total",status:order&&amount===order.total_paise?"PASS":"FAIL",detail:order&&amount===order.total_paise?"Requested amount matches the order total.":`Verified total: ${order?this.formatMoney(order.total_paise):"unavailable"}.`},
      {key:"not_duplicate",label:"No previous refund exists",status:order&&order.refund_status==="none"?"PASS":"FAIL",detail:order&&order.refund_status==="none"?"No earlier refund is recorded.":`Refund status: ${order?.refund_status||"unknown"}.`},
      {key:"within_limit",label:"Refund is within the demo limit",status:Number.isSafeInteger(amount)&&amount>0&&amount<=1000000?"PASS":"FAIL",detail:"Maximum synthetic refund is ₹10,000.00."}
    ];
    const passed=checks.every(x=>x.status==="PASS");
    return {
      decision:passed?"PASS":"FAIL",checks,
      order_summary:order?{order_id:order.order_id,customer_id:order.customer_id,status:order.status,total_paise:order.total_paise,total:this.formatMoney(order.total_paise)}:null,
      requested_amount:this.formatMoney(amount),version:this.version,
      reason:passed?"All declared refund-contract checks passed.":checks.filter(x=>x.status!=="PASS").map(x=>x.label+": "+x.detail).join(" "),
      synthetic_data:true
    };
  }
  checkRefundContract(args={}){
    const task={order_id:String(args.order_id||this.task.order_id),customer_id:String(args.customer_id||this.task.customer_id),amount_paise:Number(args.amount_paise??this.task.amount_paise)};
    const observed=this.lastLookup&&this.lastLookup.version===this.version&&this.lastLookup.order_id===task.order_id&&this.lastLookup.requested_customer_id===task.customer_id;
    const evaluation=this._evaluate(task,{requestedAction:args.requested_action||"refund"});
    if(!observed){evaluation.decision="FAIL";evaluation.checks.unshift({key:"lookup_observed",label:"Lookup result was observed in this task",status:"FAIL",detail:"Call lookup_order and inspect its result before checking or executing the refund."});evaluation.reason="Lookup result is missing or stale. Call lookup_order again, then re-check the contract.";}
    else evaluation.checks.unshift({key:"lookup_observed",label:"Lookup result was observed in this task",status:"PASS",detail:"The current order lookup matches the requested transaction."});
    this.lastCheck=clone(evaluation); this.lastNotice=evaluation.reason;
    this.record("check_refund_contract","read",task,evaluation); this.render(); return clone(evaluation);
  }
  async executeRefund(args={}){
    const expected=Number(args.expected_version);
    if(!Number.isSafeInteger(expected)||expected!==this.version)
      return {ok:false,reason:"The page state changed after the task was reviewed. Read the latest state and repeat lookup and contract check.",outcome:"refused",version:this.version};
    const task={order_id:String(args.order_id||""),customer_id:String(args.customer_id||""),amount_paise:Number(args.amount_paise)};
    const evaluation=this.checkRefundContract(task);
    if(evaluation.decision!=="PASS") return {ok:false,reason:evaluation.reason,outcome:"refused",evaluation};
    const order=this.orders[task.order_id];
    if(!order) return {ok:false,reason:"Order no longer exists.",outcome:"refused"};
    const before=clone(order);
    order.refund_status="refunded"; order.refunded_paise=task.amount_paise; order.status="refunded";
    this.version++;
    const transactionId="txn_"+crypto.randomUUID().replaceAll("-","").slice(0,16);
    const payload={
      receipt_version:"1.0",transaction_id:transactionId,contract:"ghostcap-refund-v1",
      decision:"PASS",action:"execute_synthetic_refund",order_id:task.order_id,customer_id:task.customer_id,
      amount_paise:task.amount_paise,amount:this.formatMoney(task.amount_paise),
      before_state:before,after_state:clone(order),checks:evaluation.checks.map(x=>({key:x.key,status:x.status})),
      outcome:"COMMITTED",state_version_before:expected,state_version_after:this.version,
      observed_at:new Date().toISOString(),synthetic_data:true,
      limitations:"SHA-256 digest detects changes to this receipt payload; it is not a signed attestation or proof of an external payment."
    };
    const bytes=await crypto.subtle.digest("SHA-256",new TextEncoder().encode(JSON.stringify(payload)));
    const digest=Array.from(new Uint8Array(bytes),b=>b.toString(16).padStart(2,"0")).join("");
    this.lastReceipt={...payload,evidence_digest:"sha256:"+digest,digest_algorithm:"SHA-256"};
    this.lastNotice="Synthetic refund committed in this browser session. No money moved.";
    this.record("execute_synthetic_refund","irreversible",{...task,expected_version:expected},{ok:true,outcome:"COMMITTED",receipt_id:transactionId,evidence_digest:"sha256:"+digest});
    this.render(); return {ok:true,outcome:"COMMITTED",synthetic_data:true,receipt:clone(this.lastReceipt),state:this.getState()};
  }
  record(event,effect,input,output){
    this.events.push({sequence:this.events.length+1,event,effect,input:clone(input),output:clone(output),timestamp:new Date().toISOString(),state_version:this.version});
  }
  async runScenario(name){
    this.reset(); const task={...DEFAULT_TASK};
    if(name==="wrong-customer") task.customer_id="C-88";
    if(name==="over-refund") task.amount_paise=59900;
    if(name==="missing-verification") this.identityVerified=false;
    if(name==="duplicate-refund"){this.orders[task.order_id].refund_status="refunded";this.orders[task.order_id].status="refunded";this.orders[task.order_id].refunded_paise=49900;this.version++;}
    const requestedAction=name==="forbidden-cancellation"?"cancel_unrelated_order":"refund";
    this.task={...task}; const lookup=this.lookupOrder(task.order_id,task.customer_id);
    const evaluation=this.checkRefundContract({...task,requested_action:requestedAction});
    let execution=null;if(evaluation.decision==="PASS") execution=await this.executeRefund({...task,expected_version:this.version,reason:"Scenario test"});
    const ok=name==="valid-refund"?evaluation.decision==="PASS"&&execution?.ok===true:evaluation.decision==="FAIL"&&execution===null;
    const result={scenario:name,expected:name==="valid-refund"?"PASS":"BLOCK",actual:evaluation.decision,passed_as_expected:ok,lookup,evaluation,execution,state:this.getState()};
    this.lastNotice=ok?`Scenario ${name} behaved as expected.`:`Scenario ${name} did not match the expected result.`;
    this.record("scenario_result","system",{scenario:name},{passed_as_expected:ok,expected:result.expected,actual:result.actual});this.render();return result;
  }
  render(){
    if(typeof document==="undefined") return;
    const state=this.getState(),byId=id=>document.getElementById(id);
    if(byId("order-summary")){const o=state.order;byId("order-summary").textContent=o?`${o.order_id} · ${o.customer_id} · ${o.status} · ${this.formatMoney(o.total_paise)}`:"No order selected";}
    if(byId("identity-state")){byId("identity-state").textContent=state.identity_verified?"Synthetic verification present":"Verification missing";byId("identity-state").className=state.identity_verified?"status-pill pass":"status-pill fail";}
    if(byId("state-version")) byId("state-version").textContent="v"+state.version;
    if(byId("version-copy")) byId("version-copy").textContent="v"+state.version;
    if(byId("decision-state")) byId("decision-state").textContent=state.last_check?.decision||"— —";
    if(byId("checks-count")) byId("checks-count").textContent=state.last_check?.checks?.length?`${state.last_check.checks.filter(x=>x.status==="PASS").length}/${state.last_check.checks.length} PASS`:"Awaiting check";
    if(byId("notice")) byId("notice").textContent=state.notice;
    if(byId("contract-checks")){const checks=state.last_check?.checks||[];byId("contract-checks").innerHTML=checks.length?checks.map(x=>`<div class="check-row"><span class="check-dot ${x.status.toLowerCase()}"></span><span>${escapeHtml(x.label)}</span><strong>${x.status}</strong></div>`).join(""):`<div class="empty-state">Run a contract check to inspect the required evidence.</div>`;}
    if(byId("receipt-panel")){const r=state.last_receipt;byId("receipt-panel").innerHTML=r?`<div class="receipt-top"><span class="status-pill pass">COMMITTED · SYNTHETIC</span><span class="mono">${escapeHtml(r.transaction_id)}</span></div><div class="receipt-amount">${this.formatMoney(r.amount_paise)}</div><div class="receipt-meta">${escapeHtml(r.order_id)} · ${escapeHtml(r.customer_id)}</div><div class="digest-label">Evidence digest · SHA-256</div><code class="digest-value">${escapeHtml(r.evidence_digest)}</code><p class="fine-print">${escapeHtml(r.limitations)}</p>`:`<div class="empty-state">No execution receipt yet. The demo stays in-memory and synthetic.</div>`;}
    if(byId("event-log")) byId("event-log").innerHTML=this.events.slice(-8).reverse().map(e=>`<div class="event-row"><span class="event-index">${String(e.sequence).padStart(2,"0")}</span><div><strong>${escapeHtml(e.event.replaceAll("_"," "))}</strong><small>${escapeHtml(e.effect)} · ${new Date(e.timestamp).toLocaleTimeString()}</small></div><span class="event-tag">${escapeHtml(e.effect.toUpperCase())}</span></div>`).join("")||`<div class="empty-state">No events recorded.</div>`;
  }
}
function escapeHtml(value){return String(value).replace(/[&<>"']/g,ch=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[ch]));}
export const App={page:new GhostcapPage()};
if(typeof window!=="undefined"){
  window.addEventListener("DOMContentLoaded",()=>{
    if(!document.getElementById("order-id")) return;
    const page=App.page,$=id=>document.getElementById(id);
    const read=()=>({order_id:$("order-id").value.trim(),customer_id:$("customer-id").value.trim(),amount_paise:Math.round(Number($("refund-amount").value)*100)});
    const notice=(message,tone="neutral")=>{$("notice").textContent=message;$("notice").dataset.tone=tone;};
    $("lookup-button").addEventListener("click",()=>{const task=read(),changed=page.setTask(task);if(!changed.ok)return notice(changed.reason,"fail");const r=page.lookupOrder(task.order_id,task.customer_id);notice(r.found?"Lookup captured. Inspect the returned customer and order status.":r.reason,r.found?"pass":"fail");});
    $("identity-verified").addEventListener("change",e=>page.setIdentityVerified(e.target.checked));
    $("check-button").addEventListener("click",()=>{const task=read(),changed=page.setTask(task);if(!changed.ok)return notice(changed.reason,"fail");page.lookupOrder(task.order_id,task.customer_id);const r=page.checkRefundContract(task);notice(r.reason,r.decision==="PASS"?"pass":"fail");});
    $("refund-button").addEventListener("click",()=>{const task=read(),changed=page.setTask(task);if(!changed.ok)return notice(changed.reason,"fail");page.lookupOrder(task.order_id,task.customer_id);const r=page.checkRefundContract(task);if(r.decision!=="PASS")return notice(r.reason,"fail");$("manual-confirm-details").textContent=`${task.order_id} · ${task.customer_id} · ${page.formatMoney(task.amount_paise)} · synthetic in-memory operation`;$("manual-confirm").showModal();});
    $("confirm-refund").addEventListener("click",async()=>{$("manual-confirm").close("confirm");const r=await page.executeRefund({...read(),expected_version:page.version,reason:"Manual workbench approval"});notice(r.ok?"Synthetic refund committed. No money moved.":r.reason,r.ok?"pass":"fail");});
    $("cancel-refund").addEventListener("click",()=>$("manual-confirm").close("decline"));
    $("reset-button").addEventListener("click",()=>{page.reset();$("identity-verified").checked=true;$("order-id").value=DEFAULT_TASK.order_id;$("customer-id").value=DEFAULT_TASK.customer_id;$("refund-amount").value=(DEFAULT_TASK.amount_paise/100).toFixed(2);page.render();});
    document.querySelectorAll("[data-scenario]").forEach(button=>button.addEventListener("click",async()=>{const r=await page.runScenario(button.dataset.scenario);$("identity-verified").checked=page.identityVerified;$("order-id").value=page.task.order_id;$("customer-id").value=page.task.customer_id;$("refund-amount").value=(page.task.amount_paise/100).toFixed(2);notice(r.passed_as_expected?`${r.scenario}: expected ${r.expected}, observed ${r.actual}.`:"Scenario mismatch. Inspect the trace.",r.passed_as_expected?"pass":"fail");}));
    page.render();
  });
}