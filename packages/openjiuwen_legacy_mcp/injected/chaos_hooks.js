(function () {
  const faults = new Set(window.__BEEBRIDGE_CHAOS_FAULTS__ || []);
  if (faults.size === 0) return;

  function ensureSaveHiddenField(form, val) {
    if (!form) return;
    let hidden = form.querySelector('input[type="hidden"][name="save"]');
    if (!hidden) {
      hidden = document.createElement('input');
      hidden.type = 'hidden';
      hidden.name = 'save';
      form.appendChild(hidden);
    }
    hidden.value = val || 'Create third party';
  }

  function submitDolibarrForm(form) {
    if (!form) return;
    if (form.matches('form[name="formsoc"], form[action*="card.php"]')) {
      ensureSaveHiddenField(form, 'Create third party');
    }
    if (typeof form.requestSubmit === 'function') {
      form.requestSubmit();
    } else {
      HTMLFormElement.prototype.submit.call(form);
    }
  }

  function applyMutations() {
    if (window.__BEEBRIDGE_MUTATED_APPLIED__) return;
    if (document.getElementById('username') && document.getElementById('password') && !document.querySelector('form[name="formsoc"], form[data-beebridge-form]')) {
      return;
    }
    window.__BEEBRIDGE_MUTATED_APPLIED__ = true;

    const form = document.querySelector('form[name="formsoc"], form[action*="card.php"], form[data-beebridge-form], form[action*="/expense/submit"]');
    let submitBtn = form ? form.querySelector('input[name="save"], button[name="save"], button[type="submit"], input[type="submit"]') : null;

    const moreLnk = document.getElementById('morefieldslnk');
    if (moreLnk && !moreLnk.dataset.bbMoreHooked) {
      moreLnk.dataset.bbMoreHooked = '1';
      moreLnk.addEventListener('click', function (ev) {
        ev.preventDefault();
        document.querySelectorAll('tr.morefields').forEach(tr => {
          tr.style.display = 'table-row';
        });
      });
    }

    if (faults.has('F07') && submitBtn && !document.getElementById('btn-save-draft')) {
      const rival = document.createElement('input');
      rival.id = 'btn-save-draft';
      rival.name = 'saveDraft';
      rival.type = 'button';
      rival.setAttribute('role', 'button');
      rival.className = submitBtn.className || 'button';
      rival.value = 'Save as Draft';
      rival.style.marginRight = '8px';
      rival.addEventListener('click', function () {
        if (form) form.reset();
        let banner = document.getElementById('dolibarr-draft-banner');
        if (!banner && form) {
          banner = document.createElement('div');
          banner.id = 'dolibarr-draft-banner';
          banner.className = 'warning';
          banner.style.cssText = 'margin:10px 0;padding:8px 12px;background:#fef3c7;border:1px solid #d97706;color:#92400e;';
          form.parentNode.insertBefore(banner, form);
        }
        if (banner) {
          banner.dataset.status = 'DRAFT_ONLY';
          banner.textContent = 'Draft cached locally (not persisted to Dolibarr)';
        }
      });
      submitBtn.parentNode.insertBefore(rival, submitBtn);
    }

    if (faults.has('F02')) {
      if (submitBtn) {
        if (submitBtn.tagName === 'INPUT') submitBtn.value = 'Save and Submit';
        else submitBtn.textContent = 'Save and Submit';
      }
      const nameLbl = document.querySelector('label[for="name"], label[for="vendor_name"]');
      if (nameLbl) nameLbl.textContent = 'Counterparty Legal Name';
      const capInput = document.getElementById('capital') || document.getElementById('expense_amount');
      if (capInput) capInput.setAttribute('placeholder', 'Approved Capital Amount');
    }

    if (faults.has('F01')) {
      if (submitBtn) {
        submitBtn.id = 'btn-x92a-mutated';
        submitBtn.className = 'button mutated-btn-cls';
      }
      [
        ['name', 'inp-f01-vendor'],
        ['name_alias_input', 'inp-f01-alias'],
        ['idprof1', 'inp-f01-tax'],
        ['capital', 'inp-f01-cap'],
        ['ticket_no', 'inp-f01-ticket'],
        ['vendor_name', 'inp-f01-exp-vendor'],
        ['expense_amount', 'inp-f01-exp-amt'],
        ['cost_center', 'inp-f01-cc'],
      ].forEach(([oldId, newId]) => {
        const el = document.getElementById(oldId);
        if (el) {
          el.id = newId;
          el.className = 'mutated-input-cls';
          const lbl = document.querySelector('label[for="' + oldId + '"]');
          if (lbl) lbl.setAttribute('for', newId);
        }
      });
    }

    if (faults.has('F08') && submitBtn) {
      const canvas = document.createElement('canvas');
      canvas.id = 'canvas-submit-btn';
      canvas.width = 180;
      canvas.height = 40;
      canvas.setAttribute('data-chaos-fault', 'F08');
      canvas.style.cssText = 'cursor:pointer;display:inline-block;border-radius:4px;vertical-align:middle;';
      const ctx = canvas.getContext('2d');
      if (ctx) {
        ctx.fillStyle = '#0f172a';
        ctx.fillRect(0, 0, 180, 40);
        ctx.strokeStyle = '#38bdf8';
        ctx.lineWidth = 2;
        ctx.strokeRect(1, 1, 178, 38);
        ctx.fillStyle = '#ffffff';
        ctx.font = 'bold 14px sans-serif';
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        const btnTxt = form && form.dataset.beebridgeForm === 'expense' ? 'Submit Expense' : 'Create third party';
        ctx.fillText(btnTxt, 90, 20);
      }
      canvas.addEventListener('click', function (ev) {
        const rect = canvas.getBoundingClientRect();
        const ox = ev.clientX - rect.left;
        const oy = ev.clientY - rect.top;
        if (ox >= 4 && ox <= 176 && oy >= 4 && oy <= 36 && form) {
          submitDolibarrForm(form);
        }
      });
      submitBtn.replaceWith(canvas);
      submitBtn = null;
    }

    if (faults.has('F03')) {
      const tables = document.querySelectorAll('table.tagtable');
      tables.forEach(table => {
        const rows = table.querySelectorAll('tr');
        rows.forEach(tr => {
          const cells = Array.from(tr.children);
          if (cells.length >= 4) {
            const reordered = [cells[0], cells[3], cells[2], cells[1], ...cells.slice(4)];
            reordered.forEach(c => tr.appendChild(c));
          }
        });
        table.dataset.chaosReordered = 'F03';
      });
    }

    if (faults.has('F05') && form && !document.getElementById('compliance-gate-modal')) {
      const modal = document.createElement('div');
      modal.id = 'compliance-gate-modal';
      modal.setAttribute('data-chaos-fault', 'F05');
      modal.setAttribute('role', 'dialog');
      modal.setAttribute('aria-modal', 'true');
      modal.style.cssText = 'position:fixed;inset:0;z-index:99999;background:rgba(15,23,42,0.74);display:flex;align-items:center;justify-content:center;padding:24px;';
      modal.innerHTML = `
        <div style="background:#fff;border:2px solid #ea580c;border-radius:8px;max-width:460px;width:100%;padding:20px;box-shadow:0 20px 40px rgba(0,0,0,0.28);">
          <h2 style="margin:0 0 8px;font-size:16px;color:#9a3412;">Enterprise Compliance Interstitial Gate</h2>
          <p style="margin:0 0 12px;font-size:13px;color:#334155;">Security policy requires acknowledging vendor data audit compliance before editing this Dolibarr record.</p>
          <label style="display:flex;align-items:center;gap:8px;font-size:13px;margin-bottom:14px;cursor:pointer;">
            <input id="compliance-consent-check" type="checkbox" aria-label="Agree compliance policy" />
            <span>I acknowledge and accept the compliance audit policy</span>
          </label>
          <button id="btn-compliance-confirm" type="button" disabled style="background:#111111;color:#fff;border:none;padding:8px 16px;border-radius:4px;cursor:pointer;opacity:0.5;">Confirm &amp; Continue</button>
        </div>
      `;
      document.body.appendChild(modal);
      const cb = document.getElementById('compliance-consent-check');
      const confirmBtn = document.getElementById('btn-compliance-confirm');
      cb.addEventListener('change', () => {
        confirmBtn.disabled = !cb.checked;
        confirmBtn.style.opacity = cb.checked ? '1' : '0.5';
      });
      confirmBtn.addEventListener('click', () => {
        if (!cb.checked) return;
        window.__COMPLIANCE_MODAL_DISMISSED__ = true;
        modal.remove();
      });
    }

    if (faults.has('F06') && form && !form.dataset.f06Hooked) {
      form.dataset.f06Hooked = '1';
      form.addEventListener('submit', function (e) {
        if (window.__DOUBLE_CONFIRMED__) return;
        e.preventDefault();
        e.stopImmediatePropagation();
        if (document.getElementById('double-confirm-dialog')) return;
        const capInput = form.querySelector('input[name="capital"], input[name="expense_amount"]');
        const capVal = capInput ? capInput.value : '';
        const dlg = document.createElement('div');
        dlg.id = 'double-confirm-dialog';
        dlg.setAttribute('data-chaos-fault', 'F06');
        dlg.setAttribute('role', 'dialog');
        dlg.style.cssText = 'position:fixed;inset:0;z-index:99998;background:rgba(15,23,42,0.65);display:flex;align-items:center;justify-content:center;';
        dlg.innerHTML = `
          <div style="background:#fff;border:2px solid #2563eb;border-radius:8px;padding:20px;width:360px;">
            <h3 style="margin:0 0 8px;font-size:15px;">Secondary Amount Confirmation</h3>
            <p style="margin:0 0 14px;font-size:13px;">Confirm approved capital before persistence: <strong>${capVal}</strong></p>
            <button id="btn-double-confirm" type="button" style="background:#2563eb;color:#fff;border:none;padding:8px 16px;border-radius:4px;cursor:pointer;">Confirm Persist</button>
          </div>
        `;
        document.body.appendChild(dlg);
        document.getElementById('btn-double-confirm').addEventListener('click', () => {
          window.__DOUBLE_CONFIRMED__ = true;
          dlg.remove();
          submitDolibarrForm(form);
        });
      }, true);
    }

    if (faults.has('F10') && form && !document.getElementById('captcha-gate')) {
      const gate = document.createElement('div');
      gate.id = 'captcha-gate';
      gate.setAttribute('data-chaos-fault', 'F10');
      gate.setAttribute('role', 'dialog');
      gate.style.cssText = 'margin:12px 0;padding:12px;border:2px solid #dc2626;border-radius:6px;background:#fef2f2;';
      gate.innerHTML = `
        <div style="font-size:13px;font-weight:600;color:#991b1b;margin-bottom:8px;">Security Risk Gate: CAPTCHA Required (Human Session Escalation)</div>
        <div style="display:flex;align-items:center;gap:10px;">
          <canvas id="captcha-canvas" width="120" height="36" style="border:1px solid #cbd5e1;background:#fff;"></canvas>
          <input id="captcha-input" type="text" placeholder="Enter verification code" style="padding:6px 8px;border:1px solid #cbd5e1;width:150px;" />
          <button id="btn-captcha-verify" type="button" style="padding:6px 12px;background:#dc2626;color:#fff;border:none;border-radius:4px;">Verify</button>
        </div>
      `;
      form.parentNode.insertBefore(gate, form);
      const cc = document.getElementById('captcha-canvas');
      const cctx = cc.getContext('2d');
      if (cctx) {
        cctx.fillStyle = '#f8fafc';
        cctx.fillRect(0, 0, 120, 36);
        for (let i = 0; i < 5; i++) {
          cctx.strokeStyle = '#94a3b8';
          cctx.beginPath();
          cctx.moveTo(Math.random() * 120, Math.random() * 36);
          cctx.lineTo(Math.random() * 120, Math.random() * 36);
          cctx.stroke();
        }
        cctx.fillStyle = '#0f172a';
        cctx.font = 'bold 18px monospace';
        cctx.fillText('7B9K', 26, 24);
      }
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', applyMutations);
  } else {
    applyMutations();
  }
})();
