// Closed natural variants, type-tagged so one request cannot authorize an unrelated rewrite.
export function naturalNumericReplyKind(text) {
  if (typeof text !== 'string' || text.length > 64 || /[\r\n]/u.test(text)) return false;
  const s=text.trim();
  if (/^(?:请)?(?:帮我)?(?:算一下|算算|计算一下)[零〇一二两三四五六七八九十百千万0-9]{1,8}(?:乘以?|加|[×*+])[零〇一二两三四五六七八九十百千万0-9]{1,8}[，,](?:这个算式怎么念|这个结果是多少|等于多少)[。.？?！!]?$/u.test(s)) return 'arithmetic';
  if (/^(?:这个|这段)(?:时间|工期)?范围(?:预计|大概)?(?:要等|要|需要)几天[。.？?！!]?$/u.test(s)) return 'range';
  if (/^(?:请)?用一句话(?:告诉我|说说)(?:这次)?(?:增长|上涨)了多少[。.？?！!]?$/u.test(s)) return 'sign';
  return false;
}

// Gate in RAM on ordinary numeric questions only; no logging of user text.
export function numericReplyIntent(text) {
  if (typeof text !== 'string' || text.length > 64) return false;
  // Match whole single-purpose requests only: unknown, negative and literal contexts stay stock.
  const s=text.trim();
  if (/[\r\n]/u.test(s)) return false;
  return /^(?:请(?:你)?|麻烦(?:你)?)?(?:(?:帮我)?(?:计算(?:一下)?|算一下|算算)(?:是多少|结果|这个算式)?|(?:帮我)?算(?:出)?(?:这个)?(?:结果|算式)|(?:告诉我)?(?:这次的?)?(?:偏差|误差|涨幅|增长率|变化率|数值范围|数值区间)(?:是?多少|是什么)?|(?:预计)?需要几天|(?:这个)?算式等于多少)[。？！!?]?$/u.test(s);
}

// Use only for a complete, unambiguous, single model reply. No mutation of captions/history.
const n = '[0-9]{1,8}(?:\\.[0-9]{1,4})?';
const finish = '([。！？!?]?)$';
const arithmetic = new RegExp('^((?:请(?:帮我)?)?(?:计算|算一下|算算)\\s*|算式[：:]?\\s*|)(' + n + ')\\s*([*＊+＋])\\s*(' + n + ')(\\s*(?:等于多少|是多少|是多少呢|[=＝]\\s*' + n + '))?' + finish, 'u');
const sign = new RegExp('^((?:变化率|增长率|涨幅|偏差|误差)(?:是|为|[：:])?\\s*|)[+＋](' + n + ')([%％])' + finish, 'u');
const range = new RegExp('^((?:范围|区间)(?:是|为|[：:])?\\s*|)(' + n + ')\\s*[~～]\\s*(' + n + ')(天|次|个|岁|元|米|小时|分钟|秒|度|[%％])?' + finish, 'u');

export function numericSpeechSpan(part, whole, done, eligible) {
  const allow = kind => eligible === true || eligible === kind;
  if (!eligible || done !== true || part !== whole || typeof part !== 'string' || part.length > 64) return part;
  const text = part.trim();
  const m = arithmetic.exec(text);
  if (m && allow('arithmetic')) return m[1] + m[2] + (/[*＊]/u.test(m[3]) ? '乘以' : '加') + m[4]
    + (m[5] || '').replace(/\s*[=＝]\s*/u, '等于') + m[6];
  const s = sign.exec(text);
  if (s && allow('sign')) return s[1] + '正' + s[2] + '%' + s[4];
  const r = range.exec(text);
  if (r && allow('range') && (r[1] || r[4])) return r[1] + r[2] + '到' + r[3] + (r[4] || '') + r[5];
  return part;
}
