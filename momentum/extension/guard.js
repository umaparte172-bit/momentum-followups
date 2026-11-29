// Momentum Bridge: runs first in every Momentum frame. While the tool is working (the minute after its last action), a
// message box from Momentum (alert, confirm, prompt) must never freeze the tab: it is recorded, any question is
// answered No, and the tool skips that lead with Momentum's own words. At any other time Momentum behaves as usual.
(() => {
  let top;
  try { top = window.top; void top.location.href; } catch (e) { return; }  // not a Momentum frame
  const working = () => { try { return Date.now() < (top.__momentumAgentUntil || 0); } catch (e) { return false; } };
  const note = (kind, m) => { try { (top.__momentumSeen = top.__momentumSeen || []).push(String(m == null ? '' : m)); } catch (e) { /* gone */ } };
  window.__momentumGuard = 1;
  const original = { alert: window.alert, confirm: window.confirm, prompt: window.prompt };
  window.alert = function (m) { if (working()) { note('alert', m); return undefined; } return original.alert.apply(this, arguments); };
  // Momentum asking whether to keep the session going is answered Yes, so nobody comes back to a signed-out Momentum.
  // ("Are you sure you want to log out?" and every other question are left to the person, or answered No while working.)
  const stay = /(stay|remain|keep(?: me| you)?)\s+(signed|logged)\s*in|continue (your |the |my )?(session|working)|extend (your |the |my )?session|still there|are you there|still working|keep (your |the )?session/i;
  const leave = /(log|sign) ?(me )?(out|off)\b.*\?|are you sure you want to (log|sign)/i;
  window.confirm = function (m) {
    if (stay.test(String(m || '')) && !leave.test(String(m || ''))) { note('confirm', m); return true; }
    if (working()) { note('confirm', m); return false; }
    return original.confirm.apply(this, arguments);
  };
  window.prompt = function (m) { if (working()) { note('prompt', m); return null; } return original.prompt.apply(this, arguments); };
})();
