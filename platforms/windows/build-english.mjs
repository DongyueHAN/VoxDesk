import fs from 'node:fs';
import {join} from 'node:path';
const [dict,license,base,out]=process.argv.slice(2);
const read=f=>fs.readFileSync(f,'utf8');
const phones={AA:'ɑː',AE:'æ',AH:'ʌ',AO:'ɔː',AW:'aʊ',AY:'aɪ',B:'b',CH:'tʃ',D:'d',DH:'ð',EH:'ɛ',ER:'ɜːɹ',EY:'eɪ',F:'f',G:'ɡ',HH:'h',IH:'ɪ',IY:'iː',JH:'dʒ',K:'k',L:'l',M:'m',N:'n',NG:'ŋ',OW:'oʊ',OY:'ɔɪ',P:'p',R:'ɹ',S:'s',SH:'ʃ',T:'t',TH:'θ',UH:'ʊ',UW:'uː',V:'v',W:'w',Y:'j',Z:'z',ZH:'ʒ'};
const allowed=new Set(read(join(base,'tokens.txt')).split(/\r?\n/).map(l=>l.split('\t')[0]));
const words=new Map();
function add(w,s){
 const tokens=[...s];
 if(!tokens.length||tokens.some(c=>!allowed.has(c)))throw Error(w+' '+s);
 words.set(w,tokens.join(' '));
}
for(const line of read(dict).split(/\r?\n/)){
 const [word,...sounds]=line.split('#')[0].trim().split(/\s+/);
 if(!/^[a-z]+(?:[-'][a-z]+)*$/.test(word))continue;
 // Sherpa splits punctuation before its lookup. Use a letters-only key
 // for dictionary pronunciations of contractions and hyphenated words.
 const key=/[-']/.test(word)?'xzcompound'+word.replaceAll('-','xzdxz').replaceAll("'","xzaxz"):word;
 add(key,sounds.map(p=>{
 const code=p.replace(/\d/g,'');
 if(!phones[code])throw Error(p);
 return (p.endsWith('1')?'ˈ':p.endsWith('2')?'ˌ':'')+(p==='AH0'?'ə':p==='ER0'?'ɚ':phones[code])
 }).join(''));
}
'eɪ biː siː diː iː ɛf dʒiː eɪtʃ aɪ dʒeɪ keɪ ɛl ɛm ɛn oʊ piː kjuː ɑːɹ ɛs tiː juː viː dʌbəljuː ɛks waɪ ziː'.split(' ').forEach((v,i)=>add(String.fromCharCode(97+i),'ˈ'+v));
if(words.size<100000)throw Error('incomplete');
fs.copyFileSync(license,join(out,'CMUdict-LICENSE.txt'));
fs.writeFileSync(join(out,'lexicon.txt'),read(join(base,'lexicon.txt')).trimEnd()+'\n试试 sh0 i4 sh0 i5\n'+Array.from(words,([w,p])=>w+' '+p).join('\n')+'\n');
fs.writeFileSync(join(out,'english-words.txt'),[...words.keys()].join('\n'));
console.log(words.size);
