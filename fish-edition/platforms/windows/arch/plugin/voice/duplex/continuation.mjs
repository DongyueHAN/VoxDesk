// Applied only after local routing, echo and history checks.
const clean=s=>s.replace(/[\p{P}\s]/gu,'');
const tail=/(?:因为|如果|虽然|但是|然后|或者|还有|比如|我想|我希望|我觉得|我需要|帮我|关于|一种|一个|怎么让|就是|的事|东西|能不能|让|把|跟|和|在|给|对了|先说|不对|其实|以及|还有一点)$/u;
const amend=/^(?:嗯|呃|啊)?(?:不对|说错了|改成|改为|算了|更正|我是说|应该是|换成|还是|我指的是|我的意思是|准确地说|也就是|就是|具体来说|比如|尤其是|最好|尽量|不要太|别太|只要|只说|只讲|只看|控制在|限定在|另外再|补充一下|再加上|而且|并且|以及|还要|不过要|这样就|让它|跟人|然后再)/u;
const open=/^(?:请|帮我|给我|推荐|介绍|讲讲|说说|聊聊|我想|我准备|最近|我最近|能不能|能否|麻烦)/u;
// Only classify on this view. Preserve the actual ASR finals for routing and history.
export const content=text=>clean(text.normalize('NFKC')).replace(/^[嗯呃额唔啊]+/u,'');
const lead=/(?:想问问?|请教|咨询|想知道|很好奇|比较好奇|没想明白|不太明白|有点好奇|有点困惑|想了解)(?:你|您)?(?:一下|下)?$|(?:有|想|考虑|琢磨|思考|研究|纠结|碰到|遇到|聊|问|请教|咨询)(?:着|了)?(?:一?[个件点些])?(?:问题|事情?|疑问|疑惑|困惑|想法|话题|疑点|烦恼|困扰|请求)(?:想(?:问问?|请教|咨询)(?:你|您)?)?$/u;
const question=/(?:怎么|如何|为什么|为啥|怎样|能不能|可不可以|要不要|有没有|是不是|是否|该不该|哪种|哪个|哪些|多少|什么|吗$|呢$)/u;
const shift=/^(?:顺便问|另一个问题|换个话题|换个问题|说点别的|我还有|你好|再见|对了|另外问|先不说|不聊了|不用了|算了吧?$)/u;
const constraint=/^(?:预算|时长|时间|价格|字数|长度|风格|范围|地点|人数|费用)(?:大概|最好|就|在|不|要|是|控制|限制|十|百|[一二三四五六七八九两\d])|^(?:不超过|不要超过|优先考虑|偏向于|越短越好|别超过|最好不要)/u;
function preface(s){
 return lead.test(s)&&!/(?:怎么|为什么|如何|谁|哪|什么|多少|是否|有没有|是不是)/u.test(s);
}
const condition=/^(?:如果|假如|假设|要是|万一|比如说)/u;
const lastClause=text=>content(text.split(/[，,。！？!?；;…]+/u).filter(x=>x.trim()).at(-1)||text);
export function holdMs(text,quiet=700,count=1){
 const s=content(text);
 const last=lastClause(text);
 if(count<3&&preface(last))return Math.min(1200,Math.max(0,2120-quiet));
 if(/[?？]$/u.test(text)||/(吗|呢|怎么样了?|多少|几点|什么|哪里|哪儿|怎么做|好不好)$/u.test(s))return 0;
 // Account for silence already paid for by VAD. Keep open-ended requests
 // open longer than direct answers, and close explicit finishing phrases.
 if(/(?:就这些|就这样|就行了?|好了|谢谢|可以了|就够了|吧)$/u.test(s))return 0;
 if(count>1&&question.test(last)&&!tail.test(last))return 0;
 const budget=tail.test(s)||condition.test(last)&&!question.test(last)?2120:count>=3?1080:open.test(s)||amend.test(last)||constraint.test(last)?1830:0;
 return Math.min(1200,Math.max(0,budget-quiet));
}
export function related(a,b,started=false){
 const left=content(a),right=content(b);
 if(!left||!right||shift.test(right)||/^(?:好|好的|对|是的|行|可以|谢谢|知道了|没事了)$/u.test(right))return false;
 // A preface can introduce a question. Once a reply has started require
 // explicit evidence of a follow-up rather than just a second statement.
 if(preface(left)&&right.length>=3&&(question.test(right)||!started&&/^(?:关于|最近|这几天|假如|如果|假设|我发现|我现在|我打算|我准备|我想让)/u.test(right)))return true;
 if(/^(?:请问|我想问)/u.test(right))return false;
 if(!started&&condition.test(lastClause(a))&&question.test(right))return true;
 if(!started&&constraint.test(right)&&(open.test(left)||amend.test(left)||preface(left)))return true;
 if(started&&/^(只说|只讲|只看|还有|以及|跟人)/u.test(right))return false;
 return amend.test(right)||tail.test(left)&&!open.test(right)||
   !started&&/(就是|为了|希望|想让|让).{1,12}$/u.test(left)&&/^(跟|与|向|对|在|用|通过).{2,}/u.test(right);
}
export function restricted(text){
 return /(?:密码|密钥|验证码|口令|私钥|银行卡|转账|付款|下单|删除|清空|发邮件|授权|运行命令|提交代码|执行脚本|apikey|password|token)/iu.test(clean(text));
}
