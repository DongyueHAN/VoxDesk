import {purplePendingListOutsideOwner} from './work-intent.mjs';

// Shared with the local ASR route. Never reinterpret model output, session
// titles or Markdown as commands. Navigation needs a whole, explicit request.
function parsePurplePendingCommand(text){
  if(typeof text!=='string')return null;
  const clean=text.normalize('NFKC').replace(/[\s\p{Cf}]/gu,'').replace(/^小[紫子籽资][,、。!！:]*(?=小[紫子籽资])/u,'')
    .replace(/^(?:小[紫子籽资]){1,2}[,、。!！:]*/u,'').replace(/[,。!?、.]+$/u,'');
  const cmd=clean.replace(/^(?:麻烦你?|请你?|你?(?:能不能|可不可以|能|可以))?(?:帮我|给我|替我|我想要?|我要)?[,、:]*/u,'')
    .replace(/(?:一下子?|好吗|好么|可以吗|吧|呀|啊|呢|嘛|吗)$/u,'');
  if(!cmd)return null;
  if(/^继续(?:读|念|播报|报|说)?(?:待办|代办|待处理|剩下的|剩余的)?$/u.test(cmd))
    return {kind:'resume',explicit:/待办|代办|待处理|剩下的|剩余的/u.test(cmd)};
  const denied={kind:'blocked'};
  if(/^(?:请|帮我|替我|把|将|给|去|自动|直接|全部|一键|确认){0,3}(?:批准|授权|审批|同意|拒绝|通过|放行|执行|删除|清空|勾选|关闭|修改|提交|完成)(?:它|这个|那个|这条|那条|所有|全部|第|待办|代办|待处理|会话|申请|请求|操作|任务|$)/u.test(cmd)
      ||/(?:帮我|替我|代我|自动|直接|全部|一键|点击|点一下|点下|按下|按一下)(?:点一下|点下|点击|去|按下|按一下|选择|选|点|按|把它|都|先|全部|自动|直接|一键){0,3}(?:批准|授权|审批|同意|拒绝|放行|批了|批掉|批一下)/u.test(clean))return denied;
  // Catch both word orders, including common ASR phrasing. A compound
  // request must not trigger even the otherwise safe navigation portion.
  if(/第[零〇一二三四五六七八九十百两\d]+(?:条|件|项|个|号)/u.test(cmd)
    && /(?:批|通过|授[权權]|同意|拒绝|执行|删除|提交|处理掉|完成|确认|放行|选[择中]|点[击掉]|替我|勾选|修改|关掉|关闭|解决|驳回|批准|回复|发送)/u.test(cmd))return denied;
  const open=cmd.match(/^(?:打开|进入|前往|跳到|跳转到|切到|切换到|转到|带我去|带我到|回到|回去看)(.+)$/u)
    ||cmd.match(/^把(第[零〇一二三四五六七八九十百两\d]+(?:条|件|项|个|号)(?:待办|代办|待处理|会话)?)(?:给我|帮我)?打开$/u);
  if(open){
    const target=open[1].replace(/^(?:我的)?(?:待办|代办|待处理)(?:清单|列表)?(?:里面|中的|里的|中|里|的)?/u,'');
    if(/^(?:它|这条|那条|这个|那个|唯一的|等我处理的|等我的|原)?(?:会话|待办|代办|待处理)?$/u.test(target)&&target)
      return {kind:'open'};
    const match=target.match(/^第([零〇一二三四五六七八九十百两\d]+)(?:条|件|项|个|号)?(?:待办|代办|待处理|会话|任务|对话)?(?:的?原会话)?$/u);
    if(match){
      const num=match[1].replace(/两/gu,'二');
      const digit=n=>'零一二三四五六七八九'.indexOf(n||'零');
      const cn=num.match(/^(?:([一二三四五六七八九])百(?=$|零[一二三四五六七八九]$|[一二三四五六七八九]十)零?)?(?:([一二三四五六七八九]?)十)?([一二三四五六七八九]?)$/u);
      const ordinal=/^\d{1,6}$/u.test(num)?Number(num):cn?
        digit(cn[1])*100+(cn[2]===''?1:digit(cn[2]))*10+digit(cn[3]):0;
      return {kind:'open',ordinal};
    }
    if(/^第|^(?:刚才|刚刚|上一|下一)|(?:然后|并且|批准|授权|同意|拒绝|执行|删除|清空|勾选|提交|放行|审批)/u.test(target))return denied;
    const named=target.match(/^(?:会话|对话)?[「“"『《](.+)[」”"』》](?:的?会话)?$/u);
    const title=named?.[1]??target.replace(/^(?:会话|对话|标题为)[:：]?|(?:的?会话|的?对话)$/gu,'');
    if(title&&title.length<=120&&!/[,;。!?、]/u.test(title))return {kind:'open',title};
    if(target)return denied;
  }
  // Unsupported or mixed work requests stay local; no implicit second action.
  const query=cmd.replace(/[,:、]/gu,'');
  const about=/(?:待办|代办|待处理|待确认|待审核|待审批|待授权|待回复|待回答|待判断|待选择)/u.test(query);
  const waiting=/(?:有啥|有什么|有几[件个项]|哪些|多少|几件|列出|列一下|查查|看看).{0,12}(?:未|没|没有|还没|还要|需要|该我|要|等我|得)(?:我来?|人)?(?:处理|审核|审批|确认|授权|判断|回复|选择|做完|解决)|(?:任务|事情|工作|事项|几件事|几项).{0,8}(?:需要|还要|要|该)(?:我来?|人)?处理|(?:会话|对话|事情|任务|哪些|什么|有啥|谁|哪个|几条|几件|多少).{0,18}(?:等我|等着我|需要我|要我|轮到我)|(?:需要我|要我|等我|等着我).{0,12}(?:会话|对话|处理|授权|判断|确认|回复|介入|出手)/u.test(query);
  if((about||waiting)&&query.length<=64
    && !/(?:不要|别|不用|不能|取消|批准|执行|删除|修改|清空|提交|同意|拒绝|放行|代替|做主|标记|然后|并|发给|发送|上传|转发|密码|密钥|模板|怎么写|是什么|解释|第|[;。!?])/u.test(query)
    && /^(?:现在|目前|今天|还|正|当前|我|DSH|所有|全部|有|能|请|帮我|给我|都|看|查|列|显示|说|告诉我|念|读|播报|报|打开|一共|剩下|剩余|需要|哪|什么|多少|几|谁|啥|会话|对话|等我|等着我|要我|轮到我|待|代办)/iu.test(query))
    return purplePendingListOutsideOwner(text)?{kind:'blocked',reason:'scope'}:{kind:'list'};
  if(/(?:第[零〇一二三四五六七八九十百两\d]+(?:条|件|项|个|号)?|刚才那条|刚刚那条|这一条|那一条)/u.test(query)
    && /(?:打开|进入|跳到|跳转|切到|切换|带我|原对话|详情|状态|情况|处理|操作)/u.test(query))return denied;
  if(about||waiting||/(?:会话|帮我批|替我批|待核实|等待授权|等你判断|需要你手动处理|第[零〇一二三四五六七八九十百两\d]+(?:条|件|项|个)(?:的?原会话)?(?:帮我|授权|批准|通过|同意|执行|$))/u.test(query))return denied;
  return null;
}
function parsePurpleSpokenAction(text,active){
  const parsed=parsePurplePendingCommand(text);
  if(parsed)return parsed.kind==='resume'&&!parsed.explicit&&!active?null:parsed;
  if(!active)return null;
  const value=text.normalize('NFKC').replace(/[\s\p{P}\p{Cf}]/gu,'');
  if(/^(?:小[紫子]){0,2}(?:先)?(?:暂停|暂停播报|停|停下|停一停|停一下|等一下|别读了|先别说了)$/u.test(value))return {kind:'pause'};
  if(/^(?:第?[零〇一二三四五六七八九十百两\d]+(?:条|件|项|个|号)?|这条|那条|下一条|上一条|刚才那条|打开|同意|拒绝|确认|批准|通过|授权|全部通过|都同意)(?:吧|呢|吗|呀|啊)?$/u.test(value))return {kind:'blocked'};
  return null;
}

export {parsePurplePendingCommand,parsePurpleSpokenAction};
