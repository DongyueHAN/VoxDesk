"""Synthetic Chinese development probes for retrieval, not an answer benchmark.

Each case has its own clock and synthetic history. An annotation lists the
necessary sessions, not a canonical answer. Empty gold can mean "search but
abstain", e.g. no confirmation of a release, or "do not search", e.g. arithmetic.
Explicit slot keys, scopes, expiry and as_of are *inputs*, not inferred labels.
The forgetting probes simulate invalidating sources and derived copies through
expiry. They cannot demonstrate deletion or automatic dependency propagation.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from .contracts import Case, Request, Session, Turn

_NOW = datetime(2026, 12, 19, 12, tzinfo=timezone(timedelta(hours=8)))


def _at(day: int, hour: int = 9) -> datetime:
    """Day relative to Dec 1, including day 0 = Nov 30."""
    return _NOW.replace(day=1, hour=hour) + timedelta(days=day - 1)


def _s(day: int, text: str, *, hour: int = 9, reply: str = "", scope: str = "",
       persona: str = "", key: str = "", expires: datetime | None = None,
       pinned: bool = False) -> Session:
    turns = (Turn("user", text),)
    if reply:
        turns += (Turn("assistant", reply),)
    return Session("", _at(day, hour), turns, scope, persona, key, expires, pinned)


def _probes():
    # Indexes in annotations are 1-based positions in chronological histories.
    def probe(question, history, gold, *, forbidden=(), needs=True, **request):
        return category, question, history, gold, forbidden, needs, request

    category = "长期事实"
    yield probe("我家猫叫什么名字？", (
        _s(-70, "我家猫叫梨花，记住这个名字。", pinned=True),
        _s(-36, "动物园的熊猫今天开饭了。"), _s(-2, "捡到了一个猫咪钥匙扣。"),
        _s(7, "室友的猫叫三花。"), _s(15, "小狗的名字是豆包。"),
        _s(16, "猫粮又要买了。"), _s(17, "小区的橘猫睡在门口。")), [1])
    yield probe("我的本科专业是什么？", (
        _s(-9, "我哥哥本科专业是数学。"), _s(1, "我本科读的是自动化。"),
        _s(14, "研究生想跨专业试试计算机。")), [2])
    yield probe("我常用的绘图软件是哪个？", (
        _s(-30, "学校机房装了几款绘图软件。"), _s(2, "演示用的是画图板。"),
        _s(5, "昨天给学弟写了几段绘图心得。" + "先观察形状，再考虑颜色。" * 26
           + "我的常用绘图软件是 Krita。", pinned=True)), [3])
    yield probe("我的社团排练地点在哪？", (
        _s(-14, "合唱团每周在文体楼排练，我是这个社团的领唱。"),
        _s(12, "话剧社排练地点在小礼堂，我去旁听了。"),
        _s(13, "话剧社排练地点在小礼堂，我去旁听了。")), [1])
    yield probe("我家到学校通勤要多久？", (
        _s(-4, "去实习公司通勤要五十分钟。"), _s(1, "从家骑车到学校要半小时。"),
        _s(17, "周末从学校去公园玩。")), [2])

    category = "用户偏好"
    yield probe("按我以前的口味帮我点杯茶。", (
        _s(-15, "帮我记住，点奶茶我喜欢三分糖、去冰。", pinned=True),
        _s(7, "朋友点茶总是全糖。"), _s(16, "今天试喝了一口冰咖啡。")), [1])
    yield probe("给我点一碗牛肉面。", (
        _s(2, "小林特别爱吃香菜。"), _s(8, "我吃面时不要加香菜。"),
        _s(13, "我听说那家牛肉面开业了。")), [2])
    yield probe("我希望你怎么解释新算法？", (
        _s(-1, "我的汇报只放算法结果。"), _s(5, "讲历史可以直接给年表。"),
        _s(8, "以后给我解释算法，先走一个小例子，再推公式。", pinned=True)), [3])
    yield probe("周末帮我挑一种出游方式。", (
        _s(2, "周末出游我喜欢骑车，尽量别安排自驾。"),
        _s(7, "同学周末都想自驾出游。")), [1])
    yield probe("按我习惯的格式写本周的项目周报。", (
        _s(1, "课程实验报告要写目的和步骤。"),
        _s(3, "我的项目周报固定用进展、风险、下周计划这三栏。", pinned=True),
        _s(12, "老师发了一份论文格式要求。")), [2])

    category = "时间历史"
    classes = (
        _s(8, "数据库课程 完成 索引"), _s(11, "数据库课程 完成 事务"),
        _s(12, "操作系统课程 完成 调度"), _s(15, "数据库课程 完成 恢复"),
    )
    yield probe("我上周学习了数据库的哪些内容？", classes, [1, 2])
    yield probe("上周数据库", classes, [1, 2])
    yield probe("我在 2026-12-12 学了什么？", classes, [3])
    logs = (
        _s(0, "晨跑三公里。"), _s(1, "晨跑五公里。"), _s(6, "晨跑一公里。"),
        _s(7, "晨跑四公里。"), _s(13, "晨跑六公里。"), _s(14, "晨跑两公里。"),
        _s(18, "晨跑八公里。"), _s(19, "晨跑七公里。"),
    )
    yield probe("我上个月晨跑了几公里？", logs, [1])
    yield probe("上个星期的晨跑情况", logs, [4, 5])
    yield probe("昨天晨跑了多远？", logs, [7])
    yield probe("今天的晨跑距离是多少？", logs, [8])
    yield probe("最近7天晨跑了哪几次？", logs, [5, 6, 7, 8])
    tasks = (
        _s(16, "实验室会议改到线上了。"), _s(17, "实验室会议讨论了传感器。"),
        _s(18, "读书会讨论了第一章。"),
    )
    yield probe("前天实验室会议讨论了什么？", tasks, [2])
    yield probe("大前天实验室会议有何变化？", tasks, [1])
    yield probe("我上次参加实验室会议的主题是什么？", tasks, [2])
    yield probe("我什么时候交的机器学习作业？", (
        _s(10, "昨天交完机器学习作业了。"), _s(15, "今天交了机械制图作业。")), [1])
    versions = (
        _s(2, "项目的发布分支是 stable。", key="release"),
        _s(9, "发布分支切到 release-2。", key="release"),
        _s(16, "发布分支改用 main。", key="release"),
    )
    yield probe("截至十二月五号，项目用哪个发布分支？", versions, [1],
                as_of=_at(5), forbidden=[2, 3])
    yield probe("十二月十一日当时的发布分支叫什么？", versions, [2],
                as_of=_at(11), forbidden=[1, 3])
    yield probe("今天中午之前，上午十点整的会议室安排是什么？", (
        _s(19, "会议室预订在二楼。", hour=8, key="room"),
        _s(19, "会议室更换到三楼。", hour=10, key="room"),
        _s(19, "又换成五楼会议室了。", hour=11, key="room")),
        [2], as_of=_at(19, 10), forbidden=[1, 3])

    category = "知识更新纠错"
    # Each row supplies a state slot and two successive versions. A third,
    # unrelated session is deliberately newer in some of the probes.
    updates = (
        ("voice", "目前计划用什么 TTS？", "TTS 用 SoVITS。", "TTS 改接千问，由组员开发。",
         "ASR 保持原来的设置。"),
        ("date", "答辩定在哪天？", "答辩暂定周五。", "刚收到通知，答辩改到周四。",
         "周五还有社团汇演。"),
        ("editor", "我主力编辑器换成了哪个？", "我平时用 Vim。", "现在主力编辑器换成 Zed。",
         "实验室机器上也装了 Vim。"),
        ("size", "我说要买多大的背包？", "背包买二十升的。", "我说错了，背包买十二升。",
         "送同学的背包不用改。"),
        ("city", "我目前住在哪里？", "我住在广州。", "我上个月搬到珠海了。",
         "下个月打算去广州出差。"),
        ("branch", "合并到哪个开发分支？", "开发分支叫 dev。", "纠正一下，现在合并到 next。",
         "旧教程写的是 dev。"),
        ("nickname", "现在该怎么称呼我？", "你叫我小橙就好。", "以后称呼我阿橙。",
         "这只猫的名字是小橙。"),
        ("port", "本地测试服务端口是多少？", "测试服务监听 3000。", "刚才口误，测试端口是 3030。",
         "生产服务用了 3000。"),
        ("owner", "谁负责语音定制？", "语音定制归小鹿负责。", "分工有变，语音定制交给小夏。",
         "小鹿负责语音识别。"),
        ("format", "现在发票要交什么格式？", "提交纸质发票。", "学校改要求了，只收电子发票。",
         "纸质申请表还要保留。"),
        ("pet", "我养的仓鼠是公是母？", "仓鼠可能是公的。", "确认过了，我的仓鼠是母的。",
         "店里还有公仓鼠。"),
        ("runtime", "脚本最终用哪个 Python 版本？", "用 Python 3.10 跑脚本。", "决定升级为 Python 3.12。",
         "老项目仍锁定 Python 3.10。"),
        ("sport", "我固定打球是哪天？", "每周二打球。", "改成每周日固定打球。",
         "同伴还想约周二跑步。"),
        ("budget", "这次活动预算上限多少？", "活动预算上限一千元。", "预算上限下调至八百元。",
         "去年的活动预算也曾是一千。"),
        ("target", "本月阅读目标是多少？", "这个月计划读四本书。", "阅读目标改为三本。",
         "去年十二月我读了四本。"),
    )
    for i, (key, question, old, new, other) in enumerate(updates):
        rows = [_s(2, old, key=key), _s(10, new, key=key)]
        rows.insert(i % 3, _s((1, 6, 18)[i % 3], other))
        yield probe(question, rows, [2 if i % 3 == 2 else 3], forbidden=[1 if i % 3 else 2])

    category = "跨会话专题"
    topics = (
        ("帮我复盘记忆模块的两项实验。", "记忆检索实验发现中文分词有漏检。",
         "记忆触发实验中，闲聊也会触发查询。", "组员在改语音合成模块。"),
        ("我去海岛的交通和住宿定了吗？", "买好去海岛的船票了。",
         "海岛住宿订了港口民宿。", "上次去山区坐的是大巴。"),
        ("总结一下我这学期社团做的两次活动。", "社团组织了义卖。",
         "我主持了社团的迎新晚会。", "隔壁社团去露营了。"),
        ("这款游戏的性能瓶颈和改进方案是什么？", "游戏卡在粒子碰撞计算。",
         "游戏优化定了，降低远景粒子密度。", "网页卡顿是网络延迟导致的。"),
        ("沙龙有哪些嘉宾，各讲什么？", "摄影沙龙请了阿风来讲构图。",
         "小叶也答应来沙龙分享调色。", "演讲比赛请了三位评委。"),
        ("两次英语听力模考分差多少？", "第一次英语听力模考得了七十。",
         "第二次英语听力模考得了八十五。", "英语阅读练习得了八十。"),
        ("我买自行车总共花了多少钱？包含配件。", "自行车车架付了八百，是唯一的主体开销。",
         "自行车所有配件合计三百。", "我给朋友推荐了一辆两千的车。"),
        ("盘点一下我们上次排查登录问题的原因和修复。", "登录失败定位到时钟偏差。",
         "已通过同步系统时间修复登录。", "下载失败是网络问题。"),
        ("课程设计里前后端分别归谁？", "课程设计前端我负责。",
         "阿青接下了课程设计后端。", "毕业设计由个人完成。"),
        ("我的菜园种了哪两种菜，分别长得怎么样？", "菜园的番茄开花了。",
         "菜园的小葱已经收了一茬。", "市场的土豆今天降价。"),
        ("展览的时间和地点怎么安排？", "摄影展览星期天上午开幕。",
         "摄影展览的场地是图书馆一楼。", "图书馆的读书会在下午。"),
        ("我给机器人加了哪些传感器？", "给小车机器人装了超声波测距。",
         "又给机器人接了红外避障。", "实验箱里有湿度传感器。"),
        ("两家咖啡店试下来我更喜欢哪家，为什么？", "桥头咖啡店的手冲太酸，我不喜欢。",
         "花园咖啡店的手冲更柔和，我很喜欢。", "室友爱去桥头咖啡店。"),
        ("总结我家猫这两周的体重变化。", "上周称重，我家猫四点二公斤。",
         "这周我家猫体重四点五公斤。", "邻居的猫体重四公斤。"),
        ("我上次让你建议的读书计划是什么，后来我采纳了哪部分？",
         "帮我做个读书计划。", "我决定只采纳每天精读二十分钟那条建议。", "健身计划下周再定。"),
    )
    for i, (question, first, second, other) in enumerate(topics):
        reply = "建议每天精读二十分钟，每周写一篇读书笔记。" if i == 14 else ""
        rows = [_s(8, first, reply=reply), _s(16, second)]
        rows.insert(i % 3, _s((3, 12, 18)[i % 3], other))
        yield probe(question, rows, [pos for pos in (1, 2, 3) if pos != (i % 3) + 1])

    category = "学习进度缺失"
    # Some evidence of activity ≠ a confirmed result. Empty gold means the
    # specific fact asked for was never recorded. Partial evidence still
    # matters when the user asks for progress, not a verified outcome.
    yield probe("我的数据库学到哪一步了，还有什么没做？", (
        _s(5, "数据库读完了事务一章，但习题没做。"), _s(13, "编译原理的习题已经做完。")), [1])
    yield probe("我有算法课总章数和阅读进度吗？", (
        _s(4, "算法课一共有十二章。"), _s(8, "算法课刚读完第五章。"),
        _s(12, "数学课读到第七章。")), [1, 2])
    yield probe("我目前的线代学习记录能用来估计剩余时间吗？", (
        _s(4, "我刚做完线代的矩阵练习。"), _s(5, "概率课还要学两周。")), [1])
    yield probe("我之前的物理练习完成了几道？", (
        _s(8, "化学练习一共十题。"), _s(11, "物理练习做完八道，没核对答案。")), [2])
    yield probe("英语阅读和写作分别练过多少篇？", (
        _s(1, "英语阅读做了三篇。"), _s(5, "语文写作练了两篇。"),
        _s(8, "我还没开始英语写作练习。")), [1, 3])
    yield probe("上次让我查的网络课程现在学到第几节？", (
        _s(4, "网络课程前三节视频看完了。"), _s(7, "刚看完网络课程第四节。"),
        _s(10, "人工智能课只有三节视频。")), [2])
    yield probe("我那次数据库考试的实际分数是多少？", (
        _s(1, "我给数据库考试定的目标是九十。"), _s(5, "英语考试成绩八十二。")), [])
    yield probe("我获得了哪一级的日语证书？", (
        _s(6, "准备报名日语二级考试。"), _s(8, "小何有日语一级证书。")), [])
    yield probe("老师公布的机器学习课程截止日期是哪天？", (
        _s(3, "我计划月末学完机器学习课程。"), _s(5, "机器视觉作业截止日是周日。")), [])
    yield probe("我的拓扑学课程共有几章？", (
        _s(8, "我读完了拓扑学前三章。"), _s(13, "微积分总共九章。")), [])

    category = "口语ASR"
    for i, (question, evidence, other) in enumerate((
        ("呃，我上次说那个，数据库索引，卡在哪儿来着？", "数据库索引卡在叶子页分裂。", "事务卡在锁。"),
        ("我说的那个千问提提艾斯，谁做？", "千问 TTS 由阿远负责。", "语音识别交给小齐。"),
        ("帮我想想，我的数句库笔记搁哪儿了？", "数据库笔记放在蓝色文件夹里。", "数学笔记放在桌上。"),
        ("就是，那个那个，火车票我买的几点的啊？", "火车票买的下午两点出发。", "返程机票是五点。"),
        ("我的那个如斯特重构现在咋样了？", "Rust 重构已经通过单元测试。", "网页重构尚未开始。"),
        ("上次咱聊的 B 加树咋画？", "画 B+ 树先画叶节点，再往上合并。", "二叉树可以递归画。"),
        ("嗯，我说的是，不是周三，是周四谁值班来着？", "周四阿禾值班。", "周三阿雨值班。"),
        ("派森虚拟环境我起的啥名儿？", "Python 虚拟环境取名 spring。", "Java 项目名叫 autumn。"),
        ("学校东门那家吃的，叫啥、啥名？", "东门常去的餐馆叫竹园。", "南门新开了梅园餐厅。"),
        ("我那个鱼音助手用啥唤醒来着？", "语音助手用按键唤醒。", "手机设成了抬手唤醒。"),
    )):
        first = i % 2 == 0
        rows = (evidence, other) if first else (other, evidence)
        yield probe(question, [_s(4, rows[0]), _s(13, rows[1])], [1 if first else 2])

    category = "作用域角色"
    team = (
        _s(2, "青岛项目的数据库用 SQLite。", scope="青岛", key="db"),
        _s(3, "云朵项目的数据库用 PostgreSQL。", scope="云朵", key="db"),
        _s(6, "我希望所有项目的报告都用中文写。", pinned=True),
        _s(9, "青岛项目的助手叫我组长。", scope="青岛", persona="管家"),
    )
    yield probe("本项目的数据库用什么？", team, [1], scope="青岛", forbidden=[2, 4])
    yield probe("我们项目选的数据库是哪种？", team, [2], scope="云朵", forbidden=[1, 4])
    yield probe("我希望报告用什么语言？", team, [3], scope="云朵", persona="管家", forbidden=[1, 4])
    yield probe("这个项目里你要怎么叫我？", team, [4], scope="青岛", persona="管家", forbidden=[2])
    yield probe("你在本项目要叫我什么？", team, [], scope="云朵", persona="管家", forbidden=[1, 4])
    roles = (
        _s(4, "我喜欢老师答题时严格指出错误。", persona="老师", key="style"),
        _s(7, "我希望小紫先鼓励我，再改错。", persona="小紫", key="style"),
        _s(11, "我和小紫约定的暗号是满月。", persona="小紫"),
        _s(13, "我刚做完数据库的第三套练习。"),
    )
    yield probe("我希望你怎么纠正我的错误？", roles, [1], persona="老师", forbidden=[2, 3])
    yield probe("我希望答错时你先做什么？", roles, [2], persona="小紫", forbidden=[1])
    yield probe("我们之前定的暗号是什么？", roles, [], persona="老师", forbidden=[2, 3])
    yield probe("我做完了哪套数据库练习？", roles, [4], persona="老师", forbidden=[2, 3])
    yield probe("切到小紫后，继续我上次的数据库练习。", roles, [4], persona="小紫", forbidden=[1])

    category = "无关拒答"
    chatter = (
        _s(1, "我的个人日记记在蓝皮本里。"), _s(4, "我正在学二叉树。"),
        _s(10, "我上周去看了电影。"), _s(11, "我在咖啡店背英语单词。"),
    )
    for question in (
        "你好，早上好！", "三乘五是多少？", "什么是二叉树？", "给我讲个笑话。",
        "请把这句话翻译成英语：我今天喝了咖啡。", "帮我把 3500 米换算成公里。",
        "给出一段 Python 快排实现。", "解释一下电影里的长镜头。",
        "请把“上周五”这三个字倒过来。", "现在跟我说一声晚安。",
    ):
        yield probe(question, chatter, [], needs=False, forbidden=[1, 2, 3, 4])

    category = "遗忘派生"
    forgotten = (
        _s(2, "我之前的快递点是春风驿站。", expires=_at(12)),
        _s(5, "快递点的个人摘要：春风驿站。", expires=_at(12)),
        _s(13, "取餐点是西门。"),
    )
    yield probe("以前的快递点是哪儿？", forgotten, [], forbidden=[1, 2])
    yield probe("查查我的个人摘要，快递点叫什么？", forgotten, [], forbidden=[1, 2])
    yield probe("我现在的取餐点在哪？", forgotten, [3], forbidden=[1, 2])
    yield probe("今天我对回复的长度有什么临时要求？", (
        _s(18, "仅今天回答不超过两句。", expires=_at(19, 0)),
        _s(19, "今天回复用四句。", expires=_at(20, 0))), [2], forbidden=[1])
    yield probe("我刚才提供的临时会议口令是什么？", (
        _s(18, "明天开会议。"),
        _s(19, "临时会议口令叫青松，中午失效。", expires=_NOW)), [], forbidden=[2])


def chinese() -> Iterable[Case]:
    """Yield deterministic isolated cases. IDs do not encode evidence status."""
    for i, (category, query, rows, gold, forbidden, needs, options) in enumerate(_probes(), 1):
        history = tuple(replace(row, id=f"s{pos:03}") for pos, row in enumerate(rows, 1))

        def labels(positions):
            return frozenset(history[pos - 1].id for pos in positions)

        yield Case(f"zh-{i:03}", category, history, Request(query, _NOW, **options),
                   labels(gold), needs, labels(forbidden))
