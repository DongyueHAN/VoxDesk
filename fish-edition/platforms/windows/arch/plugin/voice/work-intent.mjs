// Shared, pure work-intent policy. No content or model access.
const purpleWorkGroupScope=/[团團][队隊]|全[组組]|(?:整[个個]|全[体體])小?[组組]|[组組][员員]|(?:我|我[们們]|你[们們])小?[组組](?![装裝])|大家|同事|所有人(?!工)/u;
const purpleOutsideQuotedNames=value=>value.replace(/「[^」]*」|『[^』]*』|“[^”]*”|"[^"]*"|《[^》]*》/gu,'');

// Apply only after the pending command grammar has classified an operation
// as list. Ownership is independent of the pending noun or its word order.
export function purplePendingListOutsideOwner(text){
  if(typeof text!=='string')return false;
  const outside=purpleOutsideQuotedNames(text.normalize('NFKC').replace(/[\s\p{Cf}]/gu,''));
  return purpleWorkGroupScope.test(outside)||/他人|其他人|[别別]人|[他她]的|跨[组組]/u.test(outside);
}

export function parsePurpleWorkCommand(text){
  if(typeof text!=='string')return null;
  const spoken=text.normalize('NFKC').replace(/[\s\p{Cf}]/gu,'');
  const addressed=/^小[紫子籽资](?=[,、。!！:]|小[紫子籽资]|[我你请請帮幫给給告今昨])/u.test(spoken);
  let s=spoken
    .replace(/^小[紫子籽资][,、。!！:]*(?=小[紫子籽资])/u,'')
    .replace(/^(?:小[紫子籽资]){1,2}[,、。!！:]*/u,'').replace(/[,。!?、.]+$/u,'');
  const outside=purpleOutsideQuotedNames(s);
  const key=/(?:[汇匯]报进[度展]|日[报報]|周[报報]|工作[报報]告|工作小[结結]|工作回[顾顧]|[进進]度|[进進]展|做到哪(?:[了儿裡里]|一步)?|到哪一步|[处處]理到哪|[进進][行展]到哪|[跑进進]到哪|[还還]在[跑运運]|目前狀態|目前状态|做得怎[么麼][样樣]|[结結]果[了么麼吗嗎]|做完了?[吗嗎])/u;
  // A date plus a casual description is not a request for DSH work. Keep
  // explicit report questions/actions local, without swallowing ordinary chat.
  const dated=/(?:(?:今天|今日|昨天|昨日|前天|本周|这周|上周).{0,9}(?:(?:[做干唸念忙]|完成|[处處]理)(?:了|的)(?:什么|什麼|啥|些啥|些什么|些什麼|哪些|哪[几幾]件|[几幾]件|多少)|[进進]度|[进進]展|(?:有哪|有[几幾]|有哪些|哪[几幾]|哪些|多少).{0,12}(?:完成|做完)|(?:(?:[做干]|完成)了的(?:事情|工作)|[做干]的(?:事(?:情)?|活|工作)|工作[记記][录錄]|工作量)(?:吧|呢|嘛|呀)?$|(?:[结結]果|工作[记記][录錄]|工作量)(?:如何|怎么样|怎麼樣|是什么|是什麼|有多少|呢|吗|嗎))|(?:[做干]了(?:什么|什麼|哪些|啥)|完成了(?:什么|什麼|哪些|啥)).{0,8}(?:工作|[会會][话話]|任[务務]|事情|的)?(?:今天|今日|昨天|昨日|前天))/u;
  const dailyAlias=/^(?:告诉我|查一下|看看)?(?:今天|今日)(?:有什么|有哪些|有啥|有哪些事|有哪些工作)(?:已经|已經)?(?:做完|完成)了?$/u.test(s)
    ||/^(?:please|giveme|showme|tellme|couldyou|canyou)*(?:today['’]?sworksummary|dailyworksummary|today['’]?sworkreport)[.!?]*$/iu.test(s);
  const countAlias=/^(?:统计|統計|汇总|彙總|列一下)(?:今天|今日)(?:已[经經])?(?:完成|做完)的(?:活|事|工作|任[务務])$/u.test(s);
  const privateSummary=/(?:把项目|把專案|把專案做|把项目做).{0,24}(?:汇总|彙總|总[结結])|^列(?:出|一下)(?:我的|我做的)(?:工作|任[务務])$|^(?:帮我|幫我)?把(?:我)?手[头頭]的(?:活|事|工作|任[务務]).{0,8}(?:捋|梳理|整理)/u.test(s);
  const pendingEnglish=/^(?:which|what)(?:tasks|items|sessions)(?:are)?(?:still)?(?:waiting|pending)(?:forme)?(?:toapprove|myapproval)[?!.]*$/iu.test(s);
  const unfinishedAlias=/^(?:我)?(?:目前|现在|現在|当前|當前)?(?:还|還)?有(?:哪些|什么|什麼|啥)(?:活|事|任务|任務|工作)(?:没|沒|未|还没|還沒)(?:干完|做完|完成|处理|處理)$/u.test(s);
  const englishPrivate=/(?:today['’]?s|my|team|our|project).{0,20}(?:worksummary|workreport|taskprogress|unfinishedtasks)/iu.test(s);
  // Separate the work object from a generic progress predicate. In particular,
  // "进行到哪一步" by itself may refer to a game or other ordinary topic.
  const clause=s.split(/[,、；;。!?]|然[后後]|[并並]且|(?:再|[顺順]便)(?=帮我|幫我|把|[给給发發读讀])/u,1)[0];
  const bad=(reason='unsupported')=>({kind:'blocked',reason});
  const dateFence=/(?:昨天|昨日|昨晚|前天|上周|上週|本周|本週|这周|這週|上一周|大前天|过去|過去|最近|[这這][几幾]天|历史日报|歷史日報|年[0-9]+月|[0-9]+月[0-9]+日|[0-9]{4}[-/][0-9]{1,2}[-/][0-9]{1,2})/u;
  const taskStatus=/(?:[会會][话話]|任[务務]).{0,22}(?:[跑运運]行[吗嗎了]|在[跑运運]|有[结結]果|做完了?[吗嗎]|完成了?[吗嗎]|做得怎[样樣]|跑[完到][哪什了]|\bstatus\b)|(?:正在[运運]行|[还還]在[跑运運]|[已还還]完成).{0,8}(?:[会會][话話]|任[务務])/iu;
  const queryWords=value=>value.replace(/^(?:(?:请|請|麻烦|麻煩)你?|你?(?:能不能|可不可以|能|可以)|帮我|幫我|给我|給我|我想要?|我要){0,3}[,、:]*/u,'')
    .replace(/(?:一下子?|好吗|好嗎|好么|好麼|吧|呀|啊|呢|嘛|吗|嗎)$/u,'');
  // Reuse supported whole-query shapes as classification evidence. Only the
  // entire utterance may read; a matching first clause identifies a mixed
  // request to clarify. Match past-day equivalents only to reject their scope.
  function matchSupportedRead(value){
    const s=queryWords(value);
    if(!/^[^;。!?，,]{0,128}$/u.test(s))return null;
    if(/^(?:打开|打開|看下|看一?下|查看|看看|看|查一?下|查一?查|查询|查詢|查|报一?下|報一?下|报|報|列出|显示|顯示|说说|說說|读一?下|讀一?下|读|讀|告诉我|告訴我|总结|總結|整理|回顾|回顧)?(?:(?:大肥鱼|小紫)的?)?(?:我(?:的)?|DSH(?:的)?)?(?:今天的?|今日的?)?(?:(?:本机|本機|个人|個人|工作|会话|會話)的?)?(?:日[报報]|工作小[结結]|工作回[顾顧])$/iu.test(s)
      ||/^(?:看下|看一?下|查看|看看|查一?下|查|报一?下|報一?下|报|報|说说|說說|总结|總結|告诉我|告訴我|汇总|彙總|回顾|回顧)?(?:我(?:的)?|DSH(?:里|裡|內|内)?)?(?:今天|今日)(?:在DSH里?|在DSH裡?|我)?(?:(?:都|已经|已經|一共)?(?:做|干|忙|完成|处理|處理)(?:了|的)(?:什么|什麼|啥|些啥|些什么|些什麼|哪些|哪几件|哪幾件)(?:工作|[会會][话話]|事(?:情)?|活|任[务務])?|(?:做|干|完成)了的(?:事情|工作)|(?:有)?(?:哪些|哪[几幾]个|哪[几幾]件)(?:工作|[会會][话話]|事(?:情)?|活|任[务務])?(?:已经|已經|已经被|已經被)?(?:完成|做完)了?|[进進]度如何|有什么[进進]展)$/iu.test(s))
      return {kind:'report'};
    // Filter one permitted keyword at a time. Repeating an overlapping group
    // under an end anchor can backtrack on a long, almost matching message.
    if(/(?:跑|[运運]行|[进進]行中)/u.test(s)&&/(?:[会會][话話]|[对對][话話]|任[务務]|哪些|哪[个個])/u.test(s)
      && (taskStatus.test(value)||/^(?:(?:看看|查看|查|列出|告诉我|告訴我|显示|顯示)|(?:还有|還有|有)?(?:哪些|哪[个個]|什[么麼]))/u.test(s))
      && !s.replace(/帮我|幫我|告诉我|告訴我|显示|顯示|列出|看看|查看|查一下|查|目前|现在|現在|当前|當前|还有哪些|還有哪些|还有|還有|有|还在|還在|还|還|哪些|哪个|哪個|哪几条|哪幾條|什么|什麼|会话|會話|对话|對話|任务|任務|正在|在|跑|运行|運行|进行中|進行中/gu,''))
      return {kind:'overview',filter:'running'};
    if(/^(?:看下|看一?下|查看|看看|看|查一?下|查|查询|查詢)?(?:我的|你的|今天的?|今日的?|各个|各個|全部|当前|當前|工作|所有)?(?:[会會][话話]|任[务務])?(?:的)?(?:[进進]度|[进進]展)(?:如何|怎[么麼][样樣])?$/u.test(s))
      return /我的|工作|[会會][话話]|任[务務]/u.test(s)?{kind:'overview'}:bad('clarify');
    return null;
  }
  const knownRead=matchSupportedRead(s);
  const knownHead=s===clause?knownRead:matchSupportedRead(clause);
  const historicalRead=value=>dateFence.test(value)&&matchSupportedRead(value.replace(dateFence,'今天'));
  const declined=clause.replace(/^(?:我|你)?(?:不想|没打算|沒打算|不用|不要|别|別|不必|不是(?:要|[让讓叫请請])|要不要)(?:先|再)?(?:请|請)?(?:你)?/u,'');
  const declinedQuery=declined.replace(/^(?:今天|今日)(?=查|看|列|[读讀]|[报報])/u,'');
  if(declined!==clause&&(matchSupportedRead(declinedQuery)||historicalRead(declinedQuery)))
    return bad('action');
  // Guard explicit invalid pending queries before the separate pending reader
  // can interpret them as "list my current items". Yesterday's carryover is
  // a current item, not a historical snapshot.
  if(/待[办辦]|代[办辦]|待[处處]理/u.test(outside)){
    if(/^(?:我)?(?:不想|没打算|沒打算|不用|不要|别|別)(?:(?:要)?(?:请|請)?你)?(?:查|看|列|[读讀]|[报報])|(?:不是|[并並]非)(?:要|[让讓叫请請])(?:你)?(?:查|看|列|[读讀]|[报報])/u.test(outside))
      return bad('action');
    const withoutCarryover=outside.replace(/(?:昨天|昨日)(?:的)?[遗遺]留(?:的)?(?=待[办辦]|代[办辦]|待[处處]理)/gu,'');
    if(dateFence.test(withoutCarryover))return bad('date');
  }
  const scope=/DSH|DeepSeekHarness|工作台|[会會][话話]|日[报報]|周[报報]|工作(?:[报報]告|小[结結]|回[顾顧]|[记記][录錄])|(?:(?:手[头頭]|我的|你的|本[机機]|当前|當前|这[项項个個]|今天的|昨天的)(?:的)?(?:工作|任[务務]|[项項]目|專案)|(?:工作|任[务務]|[项項]目|專案|工程|[团團][队隊])的?[进進][度展])/iu.test(outside);
  const namedLookup=/^(?:请你?|請你?|帮我|幫我)?(?:查(?:一下)?|看(?:看|一下)?|查看|查询|查詢|告诉我|告訴我)(?:[会會][话話])?[「『“"《]/u.test(s);
  const selfProgress=addressed&&/^你(?:的)?(?:现在|現在|目前)?(?:工作|任[务務])?(?:的)?(?:[进進][度展](?:如何|怎[么麼][样樣])?|做到哪(?:一步|了)?|做到哪一步了|做完了?[吗嗎]?)$/u.test(clause);
  // Bare daily recaps and vague state questions stay local only when their
  // grammar supplies the missing scope. A vocative or the word "卡住" alone
  // does not establish a work object.
  const directDaily=/^(?:(?:请你?|請你?|告诉我|告訴我|帮我|幫我|查一下|看看|[汇匯][报報]|[报報]告|[总總][结結]|统计|統計|汇总|彙總|列出|列一下)){0,3}(?:我|你)?(?:今天|今日|昨天|昨日|前天|上[周週]|本[周週]|[这這][周週])(?:我|你)?(?:都|一共|已[经經])?(?:(?:做|干|忙|完成|[处處]理)(?:了|的)(?:什么|什麼|啥|哪些|多少)(?:活|工作|[会會][话話]|任[务務])?|(?:做|干|完成|[处處]理)(?:了)?的(?:工作|任[务務]))$/u.test(clause);
  const vaguePending=addressed&&/^我(?:这[边邊])?(?:还|還)?有(?:什么|什麼|啥|哪些)(?:还|還)?(?:要|需要|得)(?:我)?(?:点|點)(?:一下)?(?:吗|嗎|呢)?$/u.test(clause);
  const stuckWork=/^(?:(?:帮我|幫我|告诉我|告訴我|查看)){0,2}(?:今天|今日|昨天|昨日|前天|最近|这[几幾]天|這[几幾]天)(?:的)?(?:我(?:的)?|你(?:的)?|本[机機](?:的)?)?(?:活|工作|任[务務]|[会會][话話])(?:都|还|還|仍){0,2}(?:有)?(?:哪些|哪[几幾][项項件个個]|什么|什麼|啥)(?:还|還|仍)?(?:卡住了?|卡在哪(?:儿|兒|里|裡)?)(?:呢|呀|啊)?$/u.test(clause);
  const bareRecap=/^(?:告诉我|告訴我|给我看看|給我看看|查一下|说说|說說|总结(?:一下)?|總結(?:一下)?)(?:今天|今日|昨天|昨日|最近|这[几幾]天|這[几幾]天)(?:的)?(?:成果)(?:有哪些|是什么|是什麼)?$/u.test(clause);
  const unnamedTaskState=!knownRead&&/^(?:(?:刚才|剛才|之前|上次)(?:的)?)?(?:[这這那哪某][项項个個条條](?:的)?)?(?:[会會][话話]|任[务務])(?:的)?(?:现在|現在|目前|当前|當前)?(?:还有|還有|有)?(?:[进進][度展](?:如何|怎[么麼][样樣])?|(?:做到|[进進]行到|[处處]理到|到)哪(?:一步|儿|兒|里|裡)?)(?:[了呢吗嗎]){0,2}$/u.test(clause);
  const clarify=vaguePending||stuckWork||bareRecap||selfProgress||unnamedTaskState;
  const scoped=scope||namedLookup;
  const work=dailyAlias||countAlias||privateSummary||pendingEnglish||unfinishedAlias||englishPrivate||
    directDaily||clarify||knownHead||dateFence.test(outside)&&historicalRead(clause)||taskStatus.test(s)||scoped&&(key.test(s)||dated.test(s)||
      dateFence.test(outside)&&/(?:查看|查一下|告诉我|告訴我|哪些|多少|有没有|有沒有|列出|[回匯汇][顾顧總总])/u.test(outside));
  if(!work){
    // A missing work object normally leaves chat alone. Rescue only a
    // complete dated recap followed by an affirmative, expressly addressed
    // forward. Neither half alone is evidence for reopening a local query.
    const compound=s.length<=144?s.match(/^(.{1,64}?)(?:[,、；;。!?]+(?:再|然[后後]|[顺順]便|[并並]且){0,2}|再|然[后後]|[顺順]便|[并並]且)(.{1,72})$/u):null;
    if(compound){
      const recap=/^(?:统计|統計|[汇匯彙][总總]|[总總][结結]|列出|列一下)(?:一下)?(?:昨天|昨日|昨晚|前天|今天|今日)(?:我|你)?(?:都|一共|已[经經])?(?:[做干幹]完|完成|[处處]理完)(?:了)?(?:什[么麼]|啥|哪些|哪[几幾][个個件项項])(?:事(?:情)?|工作|活|任[务務])?$/u;
      const thirdParty=/^(?:把(?:(?:[这這][些份])(?:(?:[结結]果|[内內]容|清[单單]))?|[结結]果|[内內]容|清[单單]))?(?:[转轉]?[发發][给給]|[发發]送[给給]|[转轉][给給]|分享[给給])(?:[他她](?:[们們])?|[对對]方|第三方|[别別]人|(?:我(?:的)?)?(?:同事|[组組][员員]|[团團][队隊]群?|工作群|[项項]目群|專案群)|[小老]\p{Script=Han})$/u;
      if(recap.test(queryWords(compound[1]))&&thirdParty.test(queryWords(compound[2])))
        return {...bad('action'),localNotice:'我不能代你转发。请单独说你想在本机查什么。'};
    }
    return null;
  }
  if(/进度条|進度條/u.test(s)&&!/(?:日报|日報|[会會][话話]|DSH)/iu.test(s))return null;
  if(/(?:怎么写|怎麼寫|如何写|如何寫|模板|范文|範文|格式|例子|示例|定义|定義|是什么意思|啥意思|是什么|是什麼)/u.test(s)){
    // Ordinary discussion of the concept is not a request for DSH data.
    if(!/(?:今天|今日|昨天|刚才|[会會][话話]|我的|[团队隊]|工作区|DSH)/iu.test(s))return null;
    return bad();
  }
  if(/(?:不要|别|別|不用|停止|替我|代我|替你|一键|一鍵|批准|同意|拒绝|拒絕|放行|帮我执行|幫我執行|删除|刪除|清空|提交|改掉|修改|发给|發給|发到|發到|上[传傳]|转[发發]|轉[发發]|分享给|分享給|发送|發送|写入|寫入|导出|導出|然后|然後|并且|並且|[并並](?:打开|打開|同步|[发發]|[处處]理|授[权權]|[执執]行)|(?:再|[顺順]便)(?:帮我|幫我|把)?(?:[发發]|分享|批准|执行|執行|提交)|打开.{0,4}(?:并|並))/u.test(outside))
    return bad('action');
  if(purpleWorkGroupScope.test(outside)||/他的|她的|其他人的|[别別]人|跨[组組]/u.test(outside))return bad('scope');
  if(dateFence.test(outside))return bad('date');
  if(clarify||knownHead&&!knownRead)return bad('clarify');
  s=queryWords(s);
  if(dailyAlias||countAlias)return {kind:'report'};
  if(pendingEnglish||privateSummary)return bad();
  if(unfinishedAlias)return {kind:'overview',filter:'unfinished'};
  if(englishPrivate)return bad();
  if(knownRead)return knownRead;
  if(/^[^;。!?，,]{0,128}$/u.test(s)){
    const named=s.match(/^(?:关[于於]|關於|看下|看一?下|查看|看看|看|查一?下|查一?查|查|查询|查詢|说说|說說|告诉我|告訴我)?(?:[会會][话話]|[对對][话話])?(.{1,100}?)(?:(?:的)?(?:[会會][话話]|[对對][话話]))?(?:的)?(?:[进進]度(?:如何|怎[么麼][样樣]|到哪了)?|[进進]展(?:如何|怎[么麼][样樣])?|(?:已[经經])?(?:做到|跑到|[进進][行展]到|[处處]理到|[进進]到)哪(?:了|一步|里|裡|兒|儿)?|(?:[现現]在)?(?:做得怎[么麼][样樣]|有[结結]果了?|做完了|完成了|[还還]在跑))$/u);
    if(named){
      const raw=named[1];
      const q=raw.match(/^(?:「(.+)」|『(.+)』|“(.+)”|"(.+)"|《(.+)》)$/u);
      const title=(q?.slice(1).find(Boolean)??raw.replace(/^(?:目前|现在|現在|当前|當前|哪个|哪個|某个|某個|这个|這個|那个|那個)/u,''));
      if(!title||/^(?:工作|会话|會話|任务|任務|现在|現在|那条|那條|以前|我|你|它|今天|今日|各个|各個|大概|现在|現在|目前)$/u.test(title))return bad('title');
      return {kind:'progress',title,exact:!!q};
    }
  }
  return /(?:日[报報]|周[报報]|工作[报報]告|DSH|[会會][话話]|任[务務]|项目|專案|工作|今天|今日|昨天|前天|(?:查|看|显示|顯示|列出|说说|說說|告诉|告訴).{0,32}(?:[进進]度|[进進]展)|到哪|到什[么麼]程度)/iu.test(s)?bad():null;
}
