/* Pure money model - implements the "Money model" section of docs/CONTRACT.md.
 * computeFlow(song, rates, countryCode|null, streams, research|null)
 *   -> {nodes, links, gross, retained, chainSteps, country, applied}
 * Loadable in the browser (window.computeFlow) and in node (module.exports).
 */
(function (root) {
  'use strict';

  function rateSrc(rate, label) {
    return {
      name: 'rate table',
      url: (rate && rate.source_url) || null,
      detail: (label ? label + ': ' : '') + (rate ? (fmtRate(rate.value) + ' - ' + (rate.basis || '')) : 'n/a'),
      verified: !!(rate && rate.source_url),
      estimate: !(rate && rate.source_url)
    };
  }
  function fmtRate(v) {
    if (typeof v !== 'number') return String(v);
    return v < 1 ? (Math.round(v * 10000) / 100) + '%' : String(v);
  }
  function num(v, dflt) { return (typeof v === 'number' && isFinite(v)) ? v : dflt; }
  function up(s) { return String(s || '').trim().toUpperCase(); }
  function okResearch(e) { return !!(e && e.verified === true && e.url); }
  var DEAL_TYPES = ['traditional', 'co-publishing', 'administration'];
  function finite(v) { return typeof v === 'number' && isFinite(v); }
  function dealStatus(d) {
    if (!okResearch(d)) return 'not applied: unverified';
    if (DEAL_TYPES.indexOf(String(d.deal_type || '').toLowerCase()) < 0) return 'not applied: deal type unknown';
    if (!finite(d.publisher_retention_mechanical) || !finite(d.publisher_retention_performance_share)) return 'not applied: retention not given';
    return 'ok';
  }
  function researchSrc(e, detail) {
    return { name: 'Claude research', url: e.url || null, detail: detail || e.note || null, verified: e.verified === true };
  }

  function computeFlow(song, rates, countryCode, streams, research) {
    var g = rates.global || {};
    var country = null, countryKey = null;
    if (countryCode) {
      if (rates.countries && rates.countries[countryCode]) { country = rates.countries[countryCode]; countryKey = countryCode; }
      else { country = rates.default_country || null; countryKey = 'DEFAULT'; }
    }
    function R(name) {               // country override, else global
      var r = (country && country[name]) ? country[name] : g[name];
      return r || { value: 0, basis: 'missing in rate table', source_url: null };
    }
    var N = num(+streams, num(rates.default_streams, 1000000));
    var applied = [];

    // ---- research overrides (verified === true AND url only) ----
    var artistRoyaltyRate = R('artist_royalty');
    var artistRoyalty = num(artistRoyaltyRate.value, 0);
    var artistRoyaltySrc = rateSrc(artistRoyaltyRate, 'artist_royalty');
    var labelName = 'Record label (not identified)';
    var labelSrc = { name: 'unknown', url: null, detail: 'label not identified (BMAT and credits.fm have no label data)', verified: false };
    if (research) {
      if (okResearch(research.artist_royalty) && typeof research.artist_royalty.value === 'number') {
        artistRoyalty = research.artist_royalty.value;
        artistRoyaltySrc = researchSrc(research.artist_royalty, 'artist royalty ' + fmtRate(artistRoyalty));
        applied.push('artist_royalty');
      }
      if (okResearch(research.label) && research.label.name) {
        labelName = research.label.name;
        labelSrc = researchSrc(research.label, 'label: ' + research.label.name);
        applied.push('label');
      }
    }

    var gpsRate = R('gross_per_stream');
    var G = N * num(gpsRate.value, 0);
    var platform = R('platform_share'), master = R('master_share'), publishing = R('publishing_share');
    var mechShareRate = R('mechanical_share_of_publishing');
    var perfSoc, mechSoc;
    if (country) {
      perfSoc = country.performance_society || {};
      mechSoc = country.mechanical_society || {};
    } else {
      perfSoc = { name: 'Performance society (worldwide average)', commission: g.society_commission_performance, url: null };
      mechSoc = { name: 'Mechanical society (worldwide average)', commission: g.society_commission_mechanical, url: null };
    }
    var cPerfRate = perfSoc.commission || g.society_commission_performance || { value: 0 };
    var cMechRate = mechSoc.commission || g.society_commission_mechanical || { value: 0 };
    var cPerf = num(cPerfRate.value, 0), cMech = num(cMechRate.value, 0);
    var pubSharePerfRate = R('publisher_share_of_performance');
    var pubSharePerf = num(pubSharePerfRate.value, 0.5);
    var retMechDefault = R('publisher_retention_mechanical');
    var retPerfDefault = R('publisher_retention_performance_share');
    var subFeeRate = R('subpublisher_fee'), adminFeeRate = R('administrator_fee');

    var nodes = {}, order = [], linkMap = {}, linkOrder = [];
    function node(id, name, kind, source) {
      if (!nodes[id]) { nodes[id] = { id: id, name: name, kind: kind, source: source || null, _in: 0, _out: 0 }; order.push(id); }
      return nodes[id];
    }
    function link(s, t, v, tag) {
      if (!(v > 0) || !isFinite(v)) return;
      var k = s + '\u0001' + t;
      if (!linkMap[k]) { linkMap[k] = { source: s, target: t, value: 0, source_tag: tag || null }; linkOrder.push(k); }
      linkMap[k].value += v;
      nodes[s]._out += v; nodes[t]._in += v;
    }

    var where = country ? country.name : 'worldwide';
    var grossSrc = rateSrc(gpsRate, 'gross_per_stream (' + where + ')');
    node('gross', 'Gross: ' + Math.round(N).toLocaleString('en-US') + ' streams (' + where + ')', 'gross', grossSrc);
    node('dsp', 'Platform (DSP) keeps', 'dsp', rateSrc(platform, 'platform_share'));
    node('label', labelName, 'label', labelSrc);
    var masterArtist = song.master_artist || (song.recording && song.recording.artist) || 'Recording artist';
    node('artist', masterArtist + ' (artist royalty)', 'artist', artistRoyaltySrc);
    node('publishing', 'Publishing side', 'pool', rateSrc(publishing, 'publishing_share'));
    node('soc_perf', (perfSoc.name || 'Performance society') + ' (performance)', 'society',
      { name: 'rate table', url: cPerfRate.source_url || null, society_url: perfSoc.url || null, detail: (perfSoc.name || 'Performance society') + ' commission (performance) ' + fmtRate(cPerf) + (cPerfRate.basis ? ' - ' + cPerfRate.basis : ''), verified: !!cPerfRate.source_url, estimate: !cPerfRate.source_url });
    node('soc_mech', (mechSoc.name || 'Mechanical society') + ' (mechanical)', 'society',
      { name: 'rate table', url: cMechRate.source_url || null, society_url: mechSoc.url || null, detail: (mechSoc.name || 'Mechanical society') + ' commission (mechanical) ' + fmtRate(cMech) + (cMechRate.basis ? ' - ' + cMechRate.basis : ''), verified: !!cMechRate.source_url, estimate: !cMechRate.source_url });

    var DSP = G * num(platform.value, 0);
    var M = G * num(master.value, 0);
    var P = G * num(publishing.value, 0);
    link('gross', 'dsp', DSP, rateSrc(platform, 'platform_share'));
    link('gross', 'label', M, rateSrc(master, 'master_share'));
    link('label', 'artist', M * artistRoyalty, artistRoyaltySrc);
    link('gross', 'publishing', P, rateSrc(publishing, 'publishing_share'));
    var Pmech = P * num(mechShareRate.value, 0.5), Pperf = P - Pmech;
    link('publishing', 'soc_perf', Pperf, rateSrc(mechShareRate, 'performance = 1 - mechanical_share_of_publishing'));
    link('publishing', 'soc_mech', Pmech, rateSrc(mechShareRate, 'mechanical_share_of_publishing'));
    var Rperf = Pperf * (1 - cPerf), Rmech = Pmech * (1 - cMech);

    // ---- writer shares ----
    var writers = (song.writers || []).slice();
    var shares = writers.map(function (w) { return num(w.share, writers.length ? 1 / writers.length : 0); });
    var ASSUME = { name: 'assumption', url: null, detail: 'equal split - no split percentages published by BMAT or credits.fm', verified: false };
    var shareSrcs = writers.map(function (w) {
      var s = Object.assign({}, ASSUME);
      if (w.source) s.identity = w.source;   // credits.fm = writer identity only
      return s;
    });
    if (research && research.writer_shares && research.writer_shares.length) {
      writers.forEach(function (w, i) {
        research.writer_shares.forEach(function (rs) {
          if (okResearch(rs) && up(rs.writer) === up(w.name) && typeof rs.share === 'number') {
            shares[i] = rs.share; shareSrcs[i] = researchSrc(rs, 'writer share ' + fmtRate(rs.share));
            applied.push('writer_share:' + w.name);
          }
        });
      });
    }
    var tot = shares.reduce(function (a, b) { return a + b; }, 0);
    shares = shares.map(function (s) { return tot > 0 ? s / tot : (writers.length ? 1 / writers.length : 0); });

    // publisher deal overrides (per publisher name, case-insensitive)
    function deal(pubName) {
      var out = { mech: num(retMechDefault.value, 0.5), perf: num(retPerfDefault.value, 1),
        src: rateSrc(retMechDefault, 'publisher_retention_mechanical (traditional default); performance share ' + fmtRate(num(retPerfDefault.value, 1))) };
      if (research && research.publisher_deals) {
        research.publisher_deals.forEach(function (d) {
          if (dealStatus(d) === 'ok' && up(d.publisher) === up(pubName)) {
            out.mech = d.publisher_retention_mechanical;
            out.perf = d.publisher_retention_performance_share;
            out.src = researchSrc(d, (d.deal_type || 'deal') + ': keeps ' + fmtRate(out.mech) + ' of mechanicals, ' + fmtRate(out.perf) + ' of publisher performance share');
            if (applied.indexOf('publisher_deal:' + pubName) < 0) applied.push('publisher_deal:' + pubName);
          }
        });
      }
      return out;
    }

    var pubSrcByName = {};
    (song.publishers || []).forEach(function (p) { pubSrcByName[up(p.name)] = p.source; });

    var cfUrl = null;
    (song.sources || []).forEach(function (s) { if (!cfUrl && s && s.name === 'credits.fm' && s.url && /iswc/i.test(s.url)) cfUrl = s.url; });
    (song.sources || []).forEach(function (s) { if (!cfUrl && s && s.name === 'credits.fm' && s.url) cfUrl = s.url; });
    var chainSubs = {}, chainAdmins = {}, chainPubs = {}, chainWriters = [];
    if (!writers.length) {
      // No writers listed: do not invent anyone.
      var wid = 'writer:__unknown__';
      node(wid, 'Writers / publishers (not listed on credits.fm)', 'writer', { name: 'credits.fm', url: cfUrl, detail: 'no writer credits found', verified: false });
      link('soc_perf', wid, Rperf, rateSrc(cPerfRate, 'after performance society commission'));
      link('soc_mech', wid, Rmech, rateSrc(cMechRate, 'after mechanical society commission'));
      chainWriters.push('(not listed on credits.fm)');
    }
    writers.forEach(function (w, i) {
      var s = shares[i];
      var wid = 'writer:' + up(w.name);
      node(wid, w.name, 'writer', shareSrcs[i]);
      chainWriters.push(w.name + ' (' + Math.round(s * 1000) / 10 + '%)');
      link('soc_perf', wid, Rperf * (1 - pubSharePerf) * s, rateSrc(pubSharePerfRate, 'writer share of performance, paid direct by society'));
      var perfPart = Rperf * pubSharePerf * s, mechPart = Rmech * s;

      var pubs = w.publishers || [];
      var subs = pubs.filter(function (p) { return p.role === 'SubPublisher'; });
      var admins = pubs.filter(function (p) { return p.role === 'RightsAdministrator'; });
      var origs = pubs.filter(function (p) { return p.role === 'OriginalPublisher'; });
      if (!origs.length) origs = pubs.filter(function (p) { return p.role !== 'SubPublisher' && p.role !== 'RightsAdministrator'; });

      // stage list: [{id, name, kind, fee, feeRate}]
      var stages = [];
      if (subs.length) stages.push(subs.map(function (p) {
        chainSubs[p.name] = 1;
        return { id: 'sub:' + up(p.name), name: p.name + ' (sub-publisher)', kind: 'subpublisher', fee: num(subFeeRate.value, 0), feeRate: subFeeRate,
          src: pubSrcByName[up(p.name)] || w.source || null };
      }));
      if (admins.length) stages.push(admins.map(function (p) {
        chainAdmins[p.name] = 1;
        return { id: 'admin:' + up(p.name), name: p.name + ' (administrator)', kind: 'administrator', fee: num(adminFeeRate.value, 0), feeRate: adminFeeRate,
          src: pubSrcByName[up(p.name)] || w.source || null };
      }));
      if (origs.length) stages.push(origs.map(function (p) {
        chainPubs[p.name] = 1;
        return { id: 'pub:' + up(p.name), name: p.name, kind: 'publisher', pubName: p.name, src: pubSrcByName[up(p.name)] || w.source || null };
      }));

      if (!stages.length) {
        // self-published: pot goes straight to the writer
        link('soc_perf', wid, perfPart, rateSrc(pubSharePerfRate, 'publisher share of performance (no publisher listed: self-published)'));
        link('soc_mech', wid, mechPart, rateSrc(cMechRate, 'mechanicals (no publisher listed: self-published)'));
        return;
      }
      stages.forEach(function (st) { st.forEach(function (n) { node(n.id, n.name, n.kind, n.src); }); });

      // first stage receives from societies, split equally
      var cur = stages[0].map(function () { return { perf: perfPart / stages[0].length, mech: mechPart / stages[0].length }; });
      stages[0].forEach(function (n, j) {
        link('soc_perf', n.id, cur[j].perf, rateSrc(pubSharePerfRate, 'publisher share of performance x writer share'));
        link('soc_mech', n.id, cur[j].mech, rateSrc(cMechRate, 'mechanicals after commission x writer share'));
      });
      for (var k = 0; k < stages.length; k++) {
        var st = stages[k], next = stages[k + 1];
        var outs = st.map(function (n, j) {
          var a = cur[j];
          if (n.kind === 'publisher') {
            var d = deal(n.pubName);
            return { perf: a.perf * (1 - d.perf), mech: a.mech * (1 - d.mech), tag: d.src };
          }
          return { perf: a.perf * (1 - n.fee), mech: a.mech * (1 - n.fee), tag: rateSrc(n.feeRate, n.kind === 'subpublisher' ? 'subpublisher_fee' : 'administrator_fee') };
        });
        if (next) {
          var nextCur = next.map(function () { return { perf: 0, mech: 0 }; });
          st.forEach(function (n, j) {
            next.forEach(function (m, q) {
              var vp = outs[j].perf / next.length, vm = outs[j].mech / next.length;
              link(n.id, m.id, vp + vm, outs[j].tag);
              nextCur[q].perf += vp; nextCur[q].mech += vm;
            });
          });
          cur = nextCur;
        } else {
          st.forEach(function (n, j) { link(n.id, wid, outs[j].perf + outs[j].mech, outs[j].tag); });
        }
      }
    });

    // ---- retained = in - out (gross node: G - out) ----
    var retained = [];
    order.forEach(function (id) {
      var n = nodes[id];
      var inflow = id === 'gross' ? G : n._in;
      var amt = inflow - n._out;
      if (Math.abs(amt) < 1e-12 * Math.max(1, G)) amt = 0;
      if (n.kind === 'pool' || n.kind === 'gross') { if (amt === 0) return; }
      retained.push({ name: n.name, kind: n.kind, amount: amt, share: G > 0 ? amt / G : 0, source: n.source });
    });
    retained.sort(function (a, b) { return b.amount - a.amount; });

    var chainSteps = [
      { role: 'Stream', text: 'Stream in ' + (country ? country.name : 'any market (worldwide average)'), names: [], source: grossSrc },
      { role: 'DSP', text: 'DSP keeps ' + fmtRate(num(platform.value, 0)) + ', pays label ' + fmtRate(num(master.value, 0)) + ' and publishing ' + fmtRate(num(publishing.value, 0)), names: ['Platform (DSP)'], source: rateSrc(platform, 'platform_share') },
      { role: 'Societies', text: 'Performance society: ' + (perfSoc.name || '?') + ' / Mechanical society: ' + (mechSoc.name || '?'), names: [perfSoc.name, mechSoc.name], source: (function () { var both = !!(cPerfRate.source_url && cMechRate.source_url); return { name: 'rate table', url: both ? cPerfRate.source_url : null, society_url: perfSoc.url || mechSoc.url || null, detail: 'commissions: ' + nodes.soc_perf.source.detail + ' / ' + nodes.soc_mech.source.detail, verified: both, estimate: !both }; })() }
    ];
    var subN = Object.keys(chainSubs), admN = Object.keys(chainAdmins), pubN = Object.keys(chainPubs);
    if (subN.length || admN.length) chainSteps.push({ role: 'Sub-publisher / administrator', text: subN.concat(admN).join(', '), names: subN.concat(admN), source: { name: 'credits.fm', url: cfUrl, detail: 'listed on credits.fm', verified: !!cfUrl } });
    chainSteps.push({ role: 'Original publishers', text: pubN.length ? pubN.join(', ') : 'none listed (self-published)', names: pubN, source: { name: 'credits.fm', url: cfUrl, detail: 'publisher credits', verified: !!cfUrl } });
    chainSteps.push({ role: 'Writers', text: chainWriters.join(', '), names: chainWriters, source: { name: 'credits.fm', url: cfUrl, detail: 'writer identities from credits.fm; shares ' + (applied.some(function (a) { return a.indexOf('writer_share') === 0; }) ? 'from verified research' : 'ASSUMED equal split - no split percentages published by BMAT or credits.fm'), verified: !!cfUrl && applied.some(function (a) { return a.indexOf('writer_share') === 0; }), assumed: !applied.some(function (a) { return a.indexOf('writer_share') === 0; }) } });

    // ---- research application status (for the research block) ----
    var researchStatus = [];
    if (research) {
      var st = function (kind, label, e, ok, why) { researchStatus.push({ kind: kind, label: label, applied: !!ok, reason: ok ? 'applied to money flow' : why, verified: !!(e && e.verified === true) }); };
      if (research.artist_royalty) st('artist_royalty', 'artist royalty', research.artist_royalty, applied.indexOf('artist_royalty') >= 0, okResearch(research.artist_royalty) ? 'not applied: no numeric value' : 'not applied: unverified');
      if (research.label) st('label', 'label' + (research.label.name ? ': ' + research.label.name : ''), research.label, applied.indexOf('label') >= 0, okResearch(research.label) ? 'not applied: no name' : 'not applied: unverified');
      (research.writer_shares || []).forEach(function (rs) { st('writer_share', 'writer share: ' + (rs.writer || '?'), rs, applied.indexOf('writer_share:' + rs.writer) >= 0 || writers.some(function (w) { return applied.indexOf('writer_share:' + w.name) >= 0 && up(w.name) === up(rs.writer); }), okResearch(rs) ? 'not applied: writer not matched or no share' : 'not applied: unverified'); });
      (research.publisher_deals || []).forEach(function (d) { var ds = dealStatus(d); st('publisher_deal', 'publisher deal: ' + (d.publisher || '?') + ' (' + (d.deal_type || 'unknown') + ')', d, ds === 'ok' && applied.indexOf('publisher_deal:' + d.publisher) >= 0 || (ds === 'ok' && Object.keys(chainPubs).some(function (n) { return up(n) === up(d.publisher); })), ds === 'ok' ? 'not applied: publisher not in the credits chain' : ds); });
    }

    var outNodes = order.map(function (id) { var n = nodes[id]; return { id: n.id, name: n.name, kind: n.kind, source: n.source, value_in: id === 'gross' ? G : n._in, value_out: n._out }; });
    var outLinks = linkOrder.map(function (k) { return linkMap[k]; });
    return { nodes: outNodes, links: outLinks, gross: G, streams: N, retained: retained, chainSteps: chainSteps,
      country: country ? { code: countryKey, name: country.name } : null, applied: applied, researchStatus: researchStatus };
  }

  if (typeof module !== 'undefined' && module.exports) module.exports = { computeFlow: computeFlow, dealStatus: dealStatus };
  if (typeof root !== 'undefined' && root) { root.computeFlow = computeFlow; root.dealStatus = dealStatus; }
})(typeof window !== 'undefined' ? window : (typeof globalThis !== 'undefined' ? globalThis : this));
