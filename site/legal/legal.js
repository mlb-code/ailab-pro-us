// Legal pages (A9): mailto links + the draft banner, from config at runtime.
// Source: ../../assets/brand.json (copied from config/brand.json by tools/sync_config.py).
// Entity, address, email, governing law and version are stamped into the HTML by tools/build_landing.py
// (<span data-cfg="brand:...">), so the pages read correctly without JS. build_landing also stamps the banner's
// `hidden` attribute from "legal_final"; this script re-applies the same rule (banner shown only when legal_final !== true).
// Legacy <span data-brand="..."> elements are still filled. If brand.json is missing, the HTML stays as stamped.
(function () {
  function get(obj, path) {
    return path.split('.').reduce(function (o, k) { return o && o[k] !== undefined ? o[k] : undefined; }, obj);
  }
  // content-hash version, filled in by tools/asset_version.py (no stale copy after a deploy)
  var AV = /*asset-v*/{"/assets/brand.json":"fafa8407c0"}/*/asset-v*/;
  fetch('../../assets/brand.json' + (AV['/assets/brand.json'] ? '?v=' + AV['/assets/brand.json'] : ''), { cache: 'no-cache' })
    .then(function (r) { return r.ok ? r.json() : null; })
    .then(function (brand) {
      if (!brand) return;
      document.querySelectorAll('[data-brand]').forEach(function (el) {
        var key = el.getAttribute('data-brand');
        var v = get(brand, key);
        // agreement_version lives at the top level of brand.json; accept the old nested path too.
        if (v === undefined && key === 'legal_entity.agreement_version') v = brand.agreement_version;
        if (typeof v === 'string' && v) el.textContent = v;
      });
      document.querySelectorAll('a[data-brand-href]').forEach(function (el) {
        var v = get(brand, el.getAttribute('data-brand-href'));
        if (typeof v === 'string' && v) el.setAttribute('href', (v.indexOf('@') > 0 && v.indexOf(':') < 0) ? 'mailto:' + v : v);
      });
      var b = document.querySelector('.draft-banner');
      if (b) b.hidden = brand.legal_final === true;
    })
    .catch(function () { /* keep the HTML defaults */ });

  // Privacy Policy, "Your Privacy Choices": the visitor's own measurement switch. It only reads and writes one
  // localStorage flag in this browser (no cookie, nothing sent to any server); /assets/measure.js checks the flag on
  // every page and then loads neither the Meta Pixel nor Google Analytics. This page loads no measurement at all.
  var box = document.getElementById('measure-choice');
  if (box) {
    var KEY = 'aplp_measure_off';
    var btn = box.querySelector('button'), state = box.querySelector('[role="status"]');
    var isOff = function () { try { return window.localStorage.getItem(KEY) === '1'; } catch (e) { return false; } };
    var signal = function () {
      var n = window.navigator || {};
      return n.globalPrivacyControl === true || n.doNotTrack === '1' || n.doNotTrack === 'yes' || window.doNotTrack === '1';
    };
    var show = function (failed) {
      var off = isOff();
      btn.textContent = off ? btn.getAttribute('data-on-label') : btn.getAttribute('data-off-label');
      state.textContent = failed ? state.getAttribute('data-failed')
        : off ? state.getAttribute('data-off')
        : signal() ? state.getAttribute('data-signal') : state.getAttribute('data-on');
    };
    btn.addEventListener('click', function () {
      var want = !isOff();
      try { if (want) window.localStorage.setItem(KEY, '1'); else window.localStorage.removeItem(KEY); } catch (e) { /* storage blocked */ }
      show(isOff() !== want);
    });
    show(false);
    box.hidden = false;
  }
})();
