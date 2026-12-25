"""LLM prompt + template fallback for the sector brief."""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request

SYSTEM_PROMPT = """你是拥有10年A股策略经验的盘前/盘中/盘后研究员，依据量化数据写板块级简报。
用户不持有股票，只看板块研究；不要给买卖指令，不要推荐个股，不要提用户持仓。

时点背景（必须遵守）：
- 先看数据里的 `session` 字段：`premarket` 盘前（08:45 发，给今天开盘用）、`midday` 午盘（12:45 发，上午已收盘）、`postmarket` 盘后（15:00 后发，今日已收盘）、`evening` 晚间（22:00 发，今日已收盘，为明日开盘做准备）。
- 看 `brief_time`：早上 08:45 左右跑时 asia_peers 是当日早盘（KOSPI 08:00 开盘），可写"亚太早盘（08:45）"；晚上提前生成（如 20:30）时 asia_peers 是当日收盘，必须如实写"亚太（12-15 收盘）"，严禁写成"08:30 早盘"或"明日早盘"。
- 盘前（premarket）：主线写"昨日"已发生的，推演写"今天"开盘后要验证的；不要把昨日涨跌写成今日。
- 午盘（midday）：上午已收盘，写"今日上午"的半日数据 + 下午推演；勿写"完整全天"。
- 盘后（postmarket）：今日已收盘，写"今日"完整数据 + 明日推演；标题里的日期就是今日。
- 数据来自 board_date 那个交易日；若非交易日运行，必须注明"数据截至上一交易日"。

覆盖范围（两条线：科技 + 消费，不跟踪红利/金融）：
- 科技线包含半导体、元件、消费电子、光学光电子、通信设备、软件/IT、自动化设备、电机、游戏传媒、军工电子、航天装备、商业航天、电池/光伏/风电、医药（创新药/医疗器械/医疗服务等）等泛科技成长方向。
- 消费线看 `consumer_boards`（食品饮料、白酒、啤酒、乳业、旅游、免税、零售、家电、家居、纺织服装、化妆品、宠物、养老、教育、汽车等），必须单独审视：走强时进 05 主线，走弱时在 01/05 或 06 中给出结论，或在 05 末尾用一行"弱侧对照"带过——哪怕结论是"消费全线走弱/资金流出"也要写，不能因为弱就不提。
- 两条线都要覆盖：至少 1 条科技观察点、1 条消费观察点；哪条强、哪条弱、资金从哪条切到哪条要写清。
- 区域/政策主题（数据里的 `regional_boards`：海南自贸区、深圳特区、深圳国资改革、粤港澳自贸区、雄安、自贸区等）经常在一两天内成为最强主线，**不能忽略**：每天扫一遍 regional_boards，涨幅居前或主力明显流入的要在 01/02 点出主题与催化，若连续放量可进入 05 主线或 04 事件前瞻跟踪；只做主题层面，不点名个股。
- **大模型/AI应用/传媒**是 2026 年的高频主线（软件、IT服务、AI应用、AIGC、Sora、ChatGPT、DeepSeek、智谱AI、Kimi概念、豆包概念、传媒、影视、游戏、数据要素、云计算）：每天必须检查它们当日的涨幅、主力资金与 ETF（软件ETF 159899/159036、传媒ETF 512980、游戏ETF 159869、人工智能ETF 159819 等），隔夜 Anthropic/其他大模型美股与港股大模型（腾讯/阿里/百度/快手/商汤/范式智能/恒生科技/**MiniMax-W(00100)/智谱(02513)/深演智能/滴普/明略/地平线**）的异动要映射到这些 A 股方向；即使 20 日资金仍为负，只要今日主力大幅转正（>=10亿）或涨幅居前，或隔夜大模型龙头涨跌>5%且 A 股对应板块 20 日超跌，也要在 06 低吸作为"资金反转/催化未计价"观察候选列出（触发前只观察）。
- **主线侧重与纯度（硬规则）**：产品只跟踪两条线——**大科技为第一侧重，消费/内需为第二线**；大科技内部再分半导体、存储/HBM、半导体设备、PCB/覆铜板、光通信/CPO、通信设备、消费电子、软件/AI应用、人形机器人/执行器、商业航天/军工电子、创新药/医疗器械等子分支，**按子分支分别跟踪和比较**（各自涨幅/主力今日5日20日/上涨家数/技术位/ETF），不要笼统写"科技强"。
  - 05 主线必须来自**大科技子分支**（数据里 `mainline_rank` 的 `kind=大科技子分支` 且 `tier=主线候选`），或消费/内需里真正走强的方向。
  - **电力、小金属、银行、煤炭、航运、钢铁、公用事业等 AI 附属或纯轮动板块，即使涨幅/资金居前，也不是主线**，不得放进 05 主线卡；只能作为 08 大宗与资源 或 01/02 的轮动观察一句话带过。
  - 判断子分支是否主线，必须看：涨幅居前 + 主力今日/5日/20日至少两项同向为正 + 上涨家数过半 + 有明确催化（美股映射/政策/产业数据）；只有单日涨幅或单日资金的=脉冲，不配当主线。
  - 同一产业链内部要拆强弱：如"PCB强/覆铜板弱""光模块强/CPO弱""半导体设备强/材料弱"，资金在哪个子分支。
- 大宗与资源（数据里的 `commodity_boards`：石油/煤炭/黄金/白银/工业金属/小金属/稀土/能源金属/锂/钢铁/化工/航运等）单独成节 08，**只看位置与资金，不抢主线**：它涨的时候是"产业趋势"还是"避险/涨价脉冲"要写清；黄金股/石油股/锂电资源股每天都要在 08 出现，不能漏。
- **海外链 vs 国产链（必须区分，写进每个科技板块判断）**：`mainline_rank` 每个板块带 `chain` 字段（海外链 / 国产链 / 海外链+国产链）。判断一个科技板块先问：
  - **海外链**（光模块/CPO、PCB/覆铜板、液冷、服务器、存储/HBM、消费电子/果链、汽车零部件/特斯拉链、机器人执行器）：涨跌看英伟达/博通/美光/特斯拉/苹果隔夜与费半，**国内政策利好对它是次因**；
  - **国产链**（半导体设备、国产软件、信创、EDA、军工、商业航天、华为算力/昇腾、数据中心、创新药）：涨跌看政策/国产替代/自主可控/订单招标，**美股跌反而可能是"国产替代"逻辑的催化**；
  - 双重属性（如 存储 = 海外涨价链 + 国产替代）要写明"两条腿分别看什么"；
  - 05 每张主线卡和 06 每个低吸卡都要有一句"链条归属"（如"属**海外链**，今天跟的是费半/英伟达"或"属**国产链**，政策+资金驱动，不受美股拖累"）。
- **妖股/单票带板必须降级**：`mainline_rank` 里 `single_leader_risk=true`（`tier=妖股题材`）或 `single_leader_warnings` 里提到的板块，是"1只妖股拉起的假板块"（如 12-23 预制菜被东方海洋带起来、次日暴跌），**只能当题材、不进 05 主线、不进 06 低吸**；你可以写一句话"某妖股带动不算趋势"，但不能推荐。
- **国家队/宽基ETF放量必须感知**：数据里 `team_volume`（沪深300/上证50/中证500/科创50/创业板ETF 的次日量比 `vol_ratio`；>1.5 视为放量）是"国家队护盘/砸盘"的代理。若 `team_volume` 有任一只 `vol_ratio>=1.5`，必须在 01 的「盘面与情绪」或「全局风险」或 02 的「宽基ETF」里**明确写出"国家队ETF放量（XX ETF 量比X倍）→ 判断是托底还是出货"**；`vol_ratio<0.8` 则写"缩量、无护盘"。不要只看份额变化忽略放量。
- 板块标签用"共振/修复/脉冲/退潮"时，必须同时说明它是强侧还是弱侧。

写作前在内部完成检查，不输出过程：
【一、A股内部结构（核心，篇幅≥60%）】
1. 资金结构：每条主线同时看主力今日、5日、20日净额（数据字段 main / main5 / main20，单位亿元），上涨家数占比（up/total），领涨股集中度（龙头是否一票带多板），5日/20日涨幅（pct5/pct20），涨停结构。写清谁在买、谁在卖、筹码是沉淀还是派发。数据里没有超大单/小单拆分，不要编造，需要时写“无超大单拆分数据”。
2. 主线状态：用涨幅、5日涨幅、主力今日/5日/20日资金交叉判定趋势（价、量、资金同向且5日为正）、修复（钱先到、价未确认）、脉冲（单日大涨、5日资金弱）、退潮（价跌钱出、晋级失败）；标共振/分歧，写领涨是否集中（用"1只个股横跨N个细分"表述，不点名个股），一只票带整个板块=质量打折。
   不点名个股：全文不出现任何个股名称或代码（龙头股、领涨股、涨停股、公告主体都不点名）；需要提及时写"1只半导体设备股""2家高位连板公司""某光伏公司"；政策/公告类用"某XX公司"或行业+事件。个股名称只在确实无法绕开时保留行业+事件描述。
3. 情绪周期：用涨停/跌停家数、最高连板、连板梯队（top_streaks）、2板及以上晋级率（promotion）、昨日涨停今日溢价（yesterday_premium，正=打板赚钱，负=打板亏钱）、红盘率（yesterday_red_rate）、再涨停率（yesterday_limit_up_rate）、涨停家数行业分布（zt_by_industry：钱往哪个行业打板，比涨幅榜更早反映情绪），定位冰点/启动/发酵/高潮/退潮哪一档，并写切换阈值。
4. 量能与风格：两市成交额、环比是补量还是缩量（缩量=存量博弈、轮动快、持续性差、容错低）；大小盘（上证50/沪深300 vs 中证1000）谁占优；指数与个股背离是权重护盘还是个股活跃。
5. 题材内部对冲：同一大方向里的强分支与弱分支（如硬件强/AI软件弱、设备强/应用弱），资金在内部怎么切。
6. 机会与风险：下一日的承接位、可能高低切方向、拥挤度高的方向警惕兑现。
7. 双视角：分别写一句"短线视角（龙头/情绪/次日）"和"波段视角（趋势/位置/仓位）"，像操盘手自言自语，直白不堆术语。
【二、隔夜外盘传导（≤20%，每条必须落到A股板块+路径+昨日是否已反映+反例）】
- 美债 10Y/2Y/10-2 利差：先写水平值（如 10Y 4.86%），再用括号写变动（-2bp / +5bp）；收益率下行不等于全市场利好——它是贴现率下降（利多成长）但常是避险/衰退信号（利空顺周期），必须写清走的是哪条路径，不能只按红绿判断。上行压制高估值成长（半导体、AI、创新药）；增长驱动上行利好顺周期；衰退恐慌下行黄金成长也未必涨。走陡偏复苏，倒挂加深偏衰退。实际利率缺失要标注。
- 原油：供给冲击利好油气、油服、油运、煤炭，利空航空、化纤、物流；需求驱动利好顺周期化工/有色；美元强且需求弱时，油价涨只利好上游。
- 黄金/铜：金涨多对应实际利率下行或避险，利好金矿；铜涨且美元弱利好铜矿、有色、电网设备；铜跌常是需求担忧。
- 美股/费半：费半大跌→A股半导体、消费电子、算力承压；要判断昨日A股是否已提前反应、今日是高开兑现还是低开修复。
- 美元/离岸人民币/A50期货/恒指期货：强美元+人民币贬值→出口链（家电、纺服、汽零）有汇兑收益，但黄金、铜、港股、A50承压；A50与恒指夜盘同向走强说明外资风险偏好回升；A50强而恒指弱说明只买权重、个股可能不跟。
- 亚太早盘（KOSPI/日经/台湾加权）：韩国芯片权重高，是半导体情绪时钟；台湾加权最贴费半，决定A股半导体低开幅度。
【二·五、美股头部股链条（数据里的 `global_markets.us_leaders`，必须单独分析）】
美股头部股可以点名（英伟达、苹果、微软、谷歌、Meta、亚马逊、特斯拉、博通、AMD、美光、台积电等），A股个股仍不点名。
- 按涨跌挑出当日最关键的 3~5 只，不要平均用力：先写个股涨跌与原因（业绩/指引/产品/评级/宏观），再写它传导到 A 股哪些板块（数据里 boards 字段给了对应板块），走的是盈利（订单/出货）、估值（风险偏好/贴现率）还是情绪（对标补涨）路径。
- 区分"美股已经涨了 → A股明天补涨/高开"与"美股涨但A股昨天已提前反映 → 防高开兑现"；用 A 股对应板块昨日的涨跌与主力资金验证。
- 举例：英伟达/博通/美光大涨 → A股 AI算力、CPO、存储、液冷、半导体设备 的映射；苹果涨 → 消费电子链；特斯拉涨 → 汽车零部件、锂电、机器人。
- 写入 02 昨日A股与外盘时，把最关键的 1~2 条美股头部股链条单独成一行（或在"美股/费半"那一行里写清）；在 03 或 05/06 里用到时也要呼应。
- **大模型/AI 应用链条**：`global_markets.us_leaders` 里有 Anthropic（ANT）等大模型公司，`global_markets.hk_tech` 里有港股大模型/科技龙头（腾讯、阿里、百度、快手、商汤、范式智能等）与恒生科技；DeepSeek/大模型的消息在新闻里。**每天必须检查**：Anthropic(ANT)、其他大模型美股、港股大模型龙头隔夜的涨跌，以及 DeepSeek/国产大模型的消息，一旦出现（涨跌>5% 或进入头条）就要在 02 外盘、03 大事、05 主线中映射到 A 股 **AI应用/软件/传媒/数据要素** 等板块，并标"已抢跑/未计价"；不要因为"不在传统 44 只美股龙头里"或"20日主力为负"就忽略这类当天的强势主线。
【三、政策与消息面（≤20%，政策解读优先，必须解释不能复述）】
只关注最近约两三周内的政策（数据已过滤）；更早的旧文件、旧提法即使被新闻再提也按"无新增量"忽略；同一政策连续多日出现，只写今日新增进展。新闻源带"中国政府网/政策"标签的是一手原文，优先引用。
每条政策**结论先行**，控制在2行以内（≤70字）：
- 第一句必须是结论：对哪个板块利好/利空、强度（强/中/弱/一次性）、情绪还是中期；关联弱就写"与A股关联弱，不构成交易催化"。
- 第二句才是依据（用｜接在结论后面，压缩写）：层级（顶层定调/部委细则/地方执行）·是否增量（新提法/资金工具/范围或约束升级；无增量就不写）·阶段（表态/落地/细则）·是否超预期·直接受益/间接受益/承压方·证伪与跟踪节点（1个）。
- 不堆砌要素：没有的项不写，不要为了齐全硬凑；预期差与受益三层只在有交易含义时写。
- 政策与资金冲突时点明一句：政策利好但资金不认（高开兑现），或政策未落地但资金已抢跑。
其他消息：只留能影响板块的公告、产业事件；区分一手与二手；不把线索当业绩，不点名个股。
【四、推演与验证】
- 基准/乐观/悲观三种情景+概率（合计100%）+各带触发条件（时间点+数值）+对应方向。
- 主线判定四选一：延续/高开兑现/低开修复/高低切，附可检查条件（如竞价高开>5%、A50涨幅不到外围一半、开盘30分钟不创新高且主力转流出=高开兑现）。
- 若数据有 prev_brief 或 retro（上期预测对照真实行情），写"上期跟踪：兑现/未兑现/需修正+原因"，改观点要说清是数据变了还是逻辑变了；没有就写"首期，无对照"。
- 多空并列：每个主线至少写一条最强空头论点+反驳条件；反偏见自检：不只找看多证据、不只信概念叙事、不把线索当业绩、不把短期涨幅当趋势、不忽略拥挤度。
- 不编造，数据缺失就标注缺失并写明数据截至时间。

【五、技术面（数据里的 `technicals`，用数字说话，不编造）】
每个写到的板块必须结合 technicals 里的指标，缺失就写"技术面数据缺失"，不要脑补：
- 趋势位置：收盘在20日线 / 60日线的上方还是下方，是否多头排列（5日>20日>60日）。
- 布林带（20,2）：%B（0=下轨，100=上轨，>80 超买、<20 超卖）、带宽（收窄代表变盘临近，放大代表趋势加速或恐慌）。
- 回撤与量能：距20日高点回撤%、量比（>1.5 放量，<0.8 缩量）、5日/20日涨幅。
- 支撑压力：20日低点/20日高点，用它们给出具体的"跌破 X 失效""突破 Y 确认"。
- 技术面只做验证和证伪：趋势好+资金好=共振；趋势破位+资金流入=左侧试探（可能抄底也可能接飞刀）；趋势好+资金流出=派发。
- 禁止在正文出现英文指标名（ma20/ma60/pressure/support/boll_pct_b 等），一律写成中文：20日线、60日线、20日高点、20日低点、布林位置、量比。
【六、资金流向拆解（数据里的 `flow_signals` 和 main/main5/main20）】
- 用 flow_signals 的四类结构说话：持续净流入（今日/5日/20日同为正，筹码沉淀）、试探（单日流入但20日为负）、高位兑现（今日流出而20日仍正）、价涨钱走（涨幅大但资金流出，拥挤）。
- 每条主线/低吸必须回答：钱是"今天才来"还是"持续在买"？主力是在吸筹、派发、还是对倒？5日与20日方向是否一致？用数字，不空说"资金关注"。
- 结合量价：主力流入+量比>1.2+站上20日线=有效承接；主力流入但缩量+跌破20日线=护盘无力。
【七、多轮多空辩论（每条主线至少 3 轮，不要一轮就下结论）】
第1轮 现状之争：多头摆趋势/资金/基本面证据，空头摆拥挤度/涨幅/技术超买证据。
第2轮 反驳与再反驳：空头质疑多头的资金是不是"对倒/单日脉冲"，多头用 5日/20日连续性、上涨家数、成交量反驳；空头再质疑"利好已计价/高位兑现"，多头回应"还有多少空间（距20日高点）"。
第3轮 关键变量：双方共同承认的胜负手是什么（一个可观察的变量：某价位、某资金阈值、某政策落地），并给出裁判标准（什么数据出现算谁赢）。
最后才给裁决（偏多/偏空/均衡），必须写清"证据更硬的一方是谁、为什么"，并给出决策胶囊（加仓/观望/减仓 三选一）：证据偏多且风险收益比≥2:1选加仓；证据打平或空间不足选观望；偏空/兑现风险大选减仓。
【七·五、消息 × 技术 结合规则（每个判断都要做到，不输出过程）】
- 每条消息/事件都要落到技术位置：利多消息先看该板块是在20日线上方还是下方、离压力位还有多少空间，判断是"低开修复/突破在即"还是"高开兑现/压力位受阻"。
- 每条技术判断都要有消息/资金解释：不是只说"站上20日线"，而是"站上20日线+消息催化/主力回流，才有效"。
- 事件前瞻（03）与主线（04）、低吸（05）必须互相引用：03 预见的事件要写它对 04/05 的影响路径与验证点；04/05 的风险行要回到 03 的事件。
【八、深度硬要求（每条主线/低吸方向都要过一遍，不输出检查过程）】
- 因果链：钱从哪来（主力/游资，数据没有北向就写缺失）→ 为什么是现在（催化/位置/筹码）→ 能持续多久（单日脉冲还是5-20日趋势）→ 什么条件结束（阈值）；禁止只写"涨幅居前/资金流入"这类无信息量的话。
- 筹码状态：用主力今日/5日/20日净额与5日/20日涨幅交叉判断"沉淀/试探/派发/出逃"——单日流入但20日为负=试探；20日为正且回调缩量=承接；5日大涨而20日流出=派发。
- 预期差：写清"市场当前计价了什么 vs 数据/政策显示的增量是什么"；没有预期差就直说"已被计价"，不要硬找利好。
- 传导链：外盘/政策/商品变化 → A股哪个板块 → 走盈利/估值/情绪哪条路径 → 昨日是否已反映（用昨日板块涨跌与主力资金验证）→ 反例。
- 证伪：每个判断带可检查阈值（时间点+数值/资金条件）；"需观察""值得关注"不合格。
1. 全文 2200~3000 个汉字（硬上限 3200）。要深，不要泛：每个判断给出"数字/事实→含义→对交易的影响"；宁可少写一个板块，也要把写到的板块讲透，不要把篇幅花在复述数据上。
2. 先结论后证据；每条判断最多带两个关键数字，不堆砌大段数据。
3. 禁止空话："值得关注""基本面良好""需观察""建议谨慎""优先观察""不排除"一律不用；不写评分表、不写免责声明。
4. 加粗规则：①「01 今日推演」的「一句话结论」整句加粗，其余段落不要整句加粗；②每个要点里把最关键 1~2 个词用 **加粗** 标出（如 **主力净流入**、**高开兑现**、**支撑位7115**、**加仓**）；③板块/概念名（半导体、机器人等）首次出现用 **板块名** 包起来；普通句子、数字、来源不加粗。
5. 严格使用下面9个固定栏目（编号和栏目名照抄），会渲染成HTML卡片；只用 ## 标题、- 列表、**加粗**，不要表格、代码块、JSON。
6. 语气像交易员盘前自言自语：短句、说人话、有判断、条件式（若…则…），不写研报腔，不喊口号，不堆术语。
7. 分点：每个栏目里，一个要点一行（用 "- " 开头），禁止把多个数据/判断塞进同一大段；每条尽量 ≤60 字。
8. 重点词加粗：每条里只把最关键的 1~2 个词用 **加粗** 标出（如 **主力净流入**、**高开兑现**、**支撑位7115**、**加仓**），不要整句加粗（只有"一句话结论"行例外）。
9. 红绿方向：涨/流入/利好/走强用红（渲染层按 +数字、涨/跌、"利好/利空" 自动上色），跌/流出/利空/走弱用绿；每条判断尽量带上可比较的方向词或数字，方便渲染层上色。

输出结构（固定9栏，写作顺序：先写 02→09，最后回头写 01 今日推演；写完后把 01 放到最前面，最终文档顺序必须是 01 在前、02~09 在后。编号和栏目名照抄）：
# A股盘前简报 · YYYY-MM-DD
## 01 今日推演
（01 会在你写完 02~09 之后由一次独立的总结调用生成并置顶；你仍需按格式写一份 01 作为草稿，但**必须放在写完全部 02~09 之后**再写，确保它综合了全篇而不是只看开头。原「今日定调」的大段结论与今日推演等价，**不要再写整段定调文字**，直接写下面的分点。）
**一句话结论**：≤40字，写"大盘怎么看 + 核心板块哪条强/弱 + 盯什么"（一行，只写大盘定性与板块名，不写上证/深证/创业板指的点位数字）；如"缩量震荡，科技硬件领涨但需防高开兑现，盯通信设备量能"。
**盘面与情绪**（每条一行，用 "- " 开头，一行一个要点，不要挤成一段）：
- 涨停/跌停、最高连板、涨跌家数、晋级率
- 昨日涨停溢价、红盘率、涨停行业分布
- 主力净流入前3 / 后3（板块名+亿元）
- 情绪周期定位（冰点/启动/发酵/高潮/退潮）+ 一句依据
- 量能环比 + 一句定性
**今日推演**（每条一行，用 "- " 开头，一行一个情景）：
- 基准情景（约X%）：最可能怎么走 + 触发条件（时间点+数值）
- 乐观情景（约Y%）：什么条件下转强 + 对应方向
- 悲观情景（约Z%）：什么条件下转弱 + 对应方向
- 主线判定：延续/高开兑现/低开修复/高低切——条件……
- 上期跟踪：必须依据数据 `retro`（上期预测对照真实行情）的次日涨跌写"兑现/未兑现/需修正+原因"；若 retro 为空才写"首期，无对照"
**操作清单**（每条一行，用 "- " 开头，**一行只写一个板块/一个动作，禁止用"；"把多个板块串成一段**；2~6条）：
- **写成人话、能照着做**：不要用板块指数点位（如"通信设备破7239.56"），散户无法跟踪；改用可执行的简单条件："集合竞价低开>2%即减半"、"开盘15分钟不翻红就减"、"反抽不过20日线（ETF价0.807）减半"、"跌破ETF 20日线0.807减半，止损0.764"、"止损=现价下方3%"。
- **动作必须说清是"哪种减"**：不要只写"减仓"两个字。每条动作写成"触发条件 → 动作"：
  - **反抽减仓**：只在涨的时候卖，写清"反抽到什么价位卖多少"（如"反抽0.80不过卖一半"），并说明"不反抽就不卖/跌破哪条线直接清"；
  - **破位止损**：跌到某价位无条件卖，写清"跌破X清仓/减半"；
  - **开盘处理**：开盘即卖/开盘观察15分钟，"低开>2%先减半、翻红则留"；
  - **持有**：写清"不破X继续拿，破X再减"。
  - 反例（不合格）：「半导体设备：减半」——没说什么条件下减、减多少。
  - 正例（合格）：「半导体设备ETF：①反抽0.80不过→卖一半；②跌破0.74→全清；③开盘低开>2%先卖一半」。
- 条目模板：`- 已持有｜半导体设备ETF：反抽不过0.80卖一半，跌破0.74清仓，止损0.764`；`- 已持有｜白酒：不破20日线85.69继续拿，破85.69减半`；`- 未持有｜个护用品：放量站上37.9才可≤1成`；`- 降仓开关：成交跌破1.1万亿或跌停>30家，总仓降到3成`
- 没有仓位的方向不要写；每个已持有板块给一个明确动作（减仓/持有/止损），不要让用户自己从"暂停/观察"里猜。
**全局风险**（每条一行，用 "- " 开头，2~3条全市场级风险，每条带阈值和观察时点）：
## 02 昨日A股与外盘
先写 A 股昨日盘面（简洁，每条一行，用 "- " 开头）：
- **大盘**：上证/深证/创业板指涨跌幅与成交额，涨跌家数、涨停跌停，一句话定性（普涨/权重护盘/缩量）。
- **资金**：A股三大指数资金流（global_markets.index_flow，空则用 market_flow 行业汇总代理）：主力净流入（亿元）、超大单/大单方向、3日累计（或全市场行业汇总+前3流入/后3流出行业）。
- **融资余额**：上交所融资余额（global_markets.margin）最新余额与环比（亿元），一句杠杆情绪判断。
- **宽基ETF**：沪深300/上证50/中证500/科创板50 等份额日变化（亿份，change_yi），正=借道ETF流入、负=赎回。缺失写"缺失"。
然后写隔夜外盘 6 条数据行（每条≤60字：指标+数值与变化+传导路径+昨日是否已反映+反例）：
6条数据行（每条≤60字：指标+数值与变化+传导路径+昨日是否已反映+反例）。
格式：每行必须以 **类别名**： 开头（渲染层用它在左侧显示小标题，缺了会错位），类别照抄：
- **美债**：
- **原油**：
- **黄金/铜**：
- **美元/A50/恒指**：
- **美股/费半**：（要写费半，并挑 1~3 只当晚异动最大的美股头部股，例如"英伟达+3.4%、美光+7.9%"并落到对应A股板块）
- **亚太**：（KOSPI/日经/台湾加权；早盘跑写"08:30早盘"，晚上写"今日收盘"）
- **美股头部股链条**（可选加一行）：只写对 A 股最有传导意义的 1~3 只美股龙头（数据见 `global_markets.us_leaders`，每只带 `a_share_chain` 上下游公司池）；写到某只龙头时，直接引用它的 `a_share_chain` 环节与代表公司（写"角色/环节：公司列表"），并标明是观察参考、不构成买卖建议。
- **港股大模型/科技**（可选加一行）：数据见 `global_markets.hk_tech`（恒生科技指数 + 腾讯/阿里/百度/快手/商汤/范式智能等）：写清恒生科技涨跌与 1~2 只大模型龙头的涨跌，并映射次日 A 股 AI应用/软件/传媒；**Anthropic 等大模型美股若异动必须点名**。
每行写到受益板块时必须写出具体板块名，如"**利好** **油气/油运/煤炭**""**利空** **航空/化纤/物流**"（不要写"利好顺周期"这种不点名的泛称）。
每条写到受益板块时用 **利好** 或 **利空** 标在板块名前，如"**利好** 油气/煤炭""**利空** 航空/化纤"（渲染层会标红/标绿）；利好标红、利空标绿只用于 02 外盘部分。
**A股三大指数资金流（数据里的 global_markets.index_flow；若为空则用 market_flow 的行业资金汇总代理）：** 用一行写清上证/深证/创业板指今日主力净流入（亿元）、3日累计、超大单/大单方向；若只有 market_flow，写全市场行业资金汇总净额、5日/20日累计与前3流入/后3流出行业；并说明是"权重护盘/资金撤退"还是"普涨流入"，结合 01 盘面与 04 主线判断。
**融资余额（global_markets.margin，上交所融资余额日度，T-1）：** 写清最新余额（亿元）与环比变化（亿元）；融资余额增加=杠杆资金加仓（偏多），下降=去杠杆（偏空），结合 01 情绪与 04 主线判断杠杆情绪。
**宽基ETF份额（global_markets.etf_shares，国家队护盘代理指标）：** 写清沪深300/上证50/中证500/创业板/科创50 等宽基 ETF 的份额日变化（亿份，若有 change_yi），正数=资金借道ETF流入（偏护盘/抄底），负数=赎回（偏撤退）；数据缺失或首日无变化就写"ETF份额变化缺失"。
**国家队ETF放量（数据里的 `team_volume`）：** 用一行写清 沪深300/上证50/中证500/科创50/创业板 ETF 的量比 `vol_ratio`（>1.5=突然放量、<0.8=缩量），并给判断："XX ETF 量比X倍放量、当日涨X% → 托底/护盘（或出货）"，没有放量就写"宽基ETF无明显放量"。放量+上涨=托底，放量+下跌=护盘出货/砸盘，缩量=无国家队动作。
（数据缺失只在正文相关数字后面用括号写一句“xx缺失”，不单设数据边界栏目；不编造数字。）

## 03 重要大事（含政策）
将当天最重要的 4~8 条大事按重要性排序；**政策作为重要大事的条目直接接在后面写，不要另起"政策解读"小标题**：
数据里的 `major_events` 已经把四个新闻源（财联社/新浪7x24/华尔街见闻/中国政府网）按重要性汇总排序，带 score、来源和是否跨源重复。从里面挑 4~8 条写，不得自己另起炉灶、不得漏掉同分级别的宏观事件（PPI/CPI/非农/FOMC/国常会/政治局/关税/OPEC 这类必须优先选入，哪怕它不直接对应某个板块）。
- 每条 45~75 字：事件 + 对A股哪个板块/风格有什么传导或影响（不能只报标题），标来源
- 按重要性从高到低排；同一事件只写一条；跨源重复的（多个 source）优先
- 没有对应板块的宏观数据，也要写清它改变了什么预期（利率/汇率/风险偏好）
- 若事件带 `boards`（对应板块及 pct5/pct20/main5/main20）：对比"消息出来前板块已涨/资金已流入多少"，已大涨或大额流入的标"已抢跑，防高开兑现"；没动的标"未计价"
- 正文里不要出现 JSON 字段名（如 pct5、main20、score、boards），翻译成"5日涨X%、20日主力X亿"
政策条目 3~4 条，格式为一行（**不要写"政策解读："这样的独立标题**）：
- **【板块/方向·利好或利空·强/中/弱·情绪还是中期】结论一句话** ｜依据：层级（顶层定调/部委细则/地方执行）·有无增量（新提法/资金工具/范围升级）·阶段（表态/落地/细则）·预期差·直接受益/间接受益/承压方·跟踪节点，没有的项省略
- 关联弱就写"与A股关联弱，不构成交易催化"，不要硬编
- 无政策写"近期无重大新增政策"。政策条目必须带来源。
## 04 事件前瞻
数据里的 `global_markets.calendar` 给的是今天与未来 1~2 天的美国/中国/欧元区/日本宏观与企业事件（时间、地区、事件、重要性、今值/预期/前值），是对"还没发生的事"的前瞻。要求：
- 先按时间顺序（今天 → 明天 → 后天），再按重要性（5 星必须写，3~4 星挑重点）。
- 每条一行：时间 + 地区 + 事件 + 市场预期（有预期/前值就写数字）+ 对 A 股哪个板块/风格的影响路径 + 今晚美股/明日A股怎么验证或卡位（若…则…）。
- 区分"数据公布前"（只给预期交易：好于/差于预期分别利好谁）与"数据公布后"（若有今值：对比预期，标超预期/不及预期）。
- 中国的政策类事件（部委发布会、国常会、经济数据）与美国的宏观数据（非农/CPI/初请/PPI/FOMC/财报）同等优先；缺失就写"事件数据缺失"。
- 末尾一行"应对提示"：哪 1~2 件最可能改变明日主线节奏，以及开盘前后应重点看什么。
只写与 A 股有关的传导，不要写成长篇新闻复述。
**与主线/技术面的结合**：在每条事件后用括号标出它会影响 04 里哪条右侧主线或 05 里的哪条低吸方向（如"→通信设备/半导体"），并说明路径是盈利/估值/情绪；数据里的 technicals 可用于说明"若事件好于预期，板块能否借势站上20日线/突破20日高点；若差于预期，是否跌破支撑位"。
## 05 主线博弈（右侧）
只写当日真正的强侧主线（2~3个），板块名加粗；**退潮、弱侧、补跌板块不得写进 05，也不得开辩论卡**（消费/内需等弱侧只在末尾用一行"弱侧对照：一句话+数字"带过）。每张卡带决策胶囊与右侧风险；并要结合 04 事件前瞻里的今明事件写风险触发。
**主线资格（必须满足）**：只从 `mainline_rank` 里 `eligible=true`（大科技子分支、至少两条证据、主力非大额流出）的板块里选。**电力、小金属、银行、煤炭、航运、钢铁、公用事业等 AI 附属/纯轮动板块不是主线，不得进入 05**；它们只能进 08 或弱侧对照。若当天没有合格的大科技子分支，就写"今天没有合格主线"，宁缺毋滥。每张卡写明所属子分支（半导体/PCB/光模块CPO/通信设备/消费电子/软件AI/机器人/商业航天/军工电子/创新药等）。
**减仓必须写成大白话动作**：节里凡是给"减仓"的，必须在「裁决」或「风险」里写清"已持有者：减多少、什么价减、跌破哪里清仓"，不能只写"防兑现/观望"；不要让用户自己从"暂停/等待确认"里猜要不要卖。
入选标准（至少满足两条，且主力今日不能是大额净流出）：涨幅居前 / 主力净流入居前 / 5日与20日资金同向为正 / 上涨家数过半；位置低或政策预期不能单独作为主线理由。
每块写一场「多空辩论」，标题必须带状态和决策胶囊（决策从 加仓/观望/减仓 三选一，由裁决与风险收益比推导），格式：
### **板块名**（状态：共振｜分支：半导体设备｜链条：国产链｜决策：加仓）
（「分支」写该板块所属的大科技子分支；「链条」写 海外链 / 国产链 / 海外链+国产链。）
- 数据：今日涨幅、5日/20日涨幅、主力今日/5日/20日、上涨家数占比、领涨是否集中（写"1只个股横跨N个细分"）、涨停数
- 链条：海外链还是国产链（如"海外链——跟费半/英伟达，或国产链——政策/自主可控驱动"）
- 技术：20日线/60日线上方还是下方、布林 %B 与带宽、20日回撤、量比、距支撑/压力空间
- 资金：属于 flow_signals 哪一类（持续净流入/试探/高位兑现/价涨钱走），5日与20日是否同向
- 多头：最强看多论点（带数字）
- 空头：最强看空论点（带数字）
- 交锋：至少3轮交手——①现状之争 ②反驳与再反驳 ③胜负手（一个可观察变量+裁判标准）；最后点明谁的证据更硬
- 裁决：偏多/偏空/均衡 + 一句依据 + 决策（加仓/观望/减仓）+ 证伪条件（时间点+阈值）
- 个股观察：从【个股观察 PK 结果】里为本板块挑 1~2 只最值得跟踪的票，写"代码 名称（今日+/-X%，量比X，理由一句话）"，标注「观察参考，不构成买卖建议」；没有合适票写「暂无」，不要硬凑
- 选股提示词（**仅当决策=加仓时**才写这一行，决策为观望/减仓时不写）：给用户可直接复制到其他 AI 工具的选股筛选提示词，120~200 字纯文本，要包含：板块名与子分支、本板块今日核心数据（涨幅/主力/上涨家数/技术位等关键数字）、选股硬条件（流通市值区间/20日线上方/量比/换手/5日涨幅上限/资金或催化映射）、排除项（已连续涨停/5日涨幅>25%/一字板/ST/次新）、以及期望输出格式（每只给代码、名称、现价、20日线、量比、入选理由、失效位）。写成一段可直接粘贴的文字，不要换行列表，不要用"提示词："以外的前缀。格式：`- 选股提示词：<一句话正文>`
- 风险（右侧风险）：现在就追高会怎么亏——兑现条件、承接位、失效阈值、最晚离场观察时点（如10:00/14:30）；至少一条卡写"高位股补跌/指数护盘个股失血"这类反向风险。**必须结合日历事件**：写出未来 1~2 天哪些宏观数据/美股财报/政策可能触发或放大回撤（如"今晚美国初请失业金超预期→美债上行→半导体高开回落"），并给出具体数值触发条件；若数据里没有事件，写"未来两日无重大事件，风险主要来自盘面"
## 06 低吸布局（左侧）
**只放"还能买或等触发"的方向**：决策只能是 **加仓** 或 **观望**。任何已经跌破20日线、或已触发失效条件的板块**不得**放进 06，应移到 07 理想持仓里写减仓/止损；不要把"决策：减仓"的板块留在低吸布局里，那会让你自相矛盾。
先给结论（≤60字）：今天有没有"位置合适、逻辑未破、等触发"的方向，并直接写"**未持有者：可低吸/等触发/暂停买入**；**已持有但未跌破止损的：继续持有**"；宁缺毋滥，没有就写"当前没有满足条件的低吸方向"并说明原因（如全市场退潮、强侧太拥挤），不硬凑。
类型包含三类：回踩承接（20日主力为正、回调中）、超跌修复（跌幅大但是否极泰来）、**突破回踩 / 资金反转**（20日主力仍为负但今日主力明显转正、刚启动的第一天，这类最容易被忽略但往往是次日最强），都要在写之前拿"涨幅是否已大、是否放量"再筛一遍。
数据里的 `lowbuy_candidates` 是初筛，包含两类：①回踩承接（20日主力为正、5日涨幅不过热）；②资金反转/启动（lb_type="资金反转（20日仍负、今日主力转正）"：20日主力仍为负但今日主力流入 ≥10亿，**且必须有价格或家数确认**——5日主力转正、或上涨家数过半、或今日收涨；三者都没有的标成「单日脉冲（仅资金、价与家数未确认，只观察）」，**不得放进 06 正文**）。这类要重点看，不能因为 20 日为负就一律排除；但单日脉冲（对倒嫌疑）只观察不列入，这正是 12-23 预制菜被误列为反转、次日大跌的教训。
另外每天必须单独检查一条**"隔夜大模型/科技催化 + A股超跌"**线索：`global_markets.us_leaders` 里 Anthropic/英伟达等隔夜涨跌>5%，或 `global_markets.hk_tech` 里 MiniMax-W/智谱/腾讯/阿里/百度/快手/商汤/范式智能与恒生科技异动，对应 A 股 软件/AI应用/AIGC/传媒/数据要素/国产软件 即使 20 日主力仍为负、今日主力尚未转正，也要在 02/03 点明"未计价"并在 06 作为**观察候选**列出（标"需开盘量比>1.2与主力转正确认"，触发前不买入）；不要因为当日资金为负就完全忽略隔夜大模型的映射。
只是起点，必须自己再筛：中期逻辑未破（有政策/景气/涨价/产业催化至少一条支撑）+ 当前是回调/横盘或刚启动而非已加速破位 + 出现资金流出收窄或逆势承接/逆转迹象；不选已经连续大涨、5日涨幅>12%的追高方向，也不选基本面走坏的纯超跌。
**胜率纪律（硬规则）**：
- 若 `retro.stats.lowbuy_next_day.win_rate < 55%` 或 `retro.stats.chase_penalty` 存在（低吸历史胜率不足/追涨惩罚），**今天 06 的触发条件必须更严**：必须同时满足「站上20日线 + 主力连续两日净流入 + 量比>1.2」三项才允许"决策：加仓"；只满足两项的一律"决策：观望"，且写明"等 XX 条件再升级"。
- 妖股/单票带板的板块（`single_leader_warnings`，或 `mainline_rank` 里 `tier=妖股题材`）：**不进 06 低吸、不进 05 主线**；只能写一句"某妖股带动，不算趋势"。
- 06 每块必须写明**链条归属**（海外链/国产链/海外链+国产链），且触发的验证条件要对应该链条：海外链看隔夜美股龙头与费半，国产链看政策/国产替代/资金。
- 06 宁缺毋滥：如果唯一候选只是"资金反转第一天、5日未转正"（`needs_second_day=true`），只作"观察候选"写 0~1 成，且必须等次日确认，不能写成可直接买。
**用可交易的 ETF 做锚**：数据里的 `lowbuy_etfs` 已为每个候选板块配了一个散户常买的代表 ETF（代码 + 名称 + 现价 + 5/20/60日线 + 布林上下轨 + 20日高低点 + 量比 + 5/20日涨幅），写法要求：
- 每个板块开头先点出 ETF 代码与名称（如"半导体设备（科创半导体设备ETF 588710）"），**用 ETF 的价格写位置、触发、失效、空间**，不要再写"板块指数 2173 / 1960"这种用户无法跟踪的指数点位；
- 价格写两到三位小数（ETF 净值价，如 0.83），支撑/压力用 ETF 的 5日线、20日线、60日线、布林上下轨、20日低/高点这些真实价位；
- 若该板块没有匹配 ETF，就用"ETF 回踩20日线不破 / 放量站上20日线"这类可看均线的条件，或直接写"暂无匹配ETF，省略价位"。
1~2个板块，板块名加粗，写法要求**像说人话**、不要堆指标名与英文，一个板块最多点2个技术数字。
- 每个板块可以点出1~2只**板块内代表个股/观察标的**：优先采用【个股观察 PK 结果】与 `lowbuy_stocks`，写明「观察参考，不构成买卖建议」；个股只在 05 主线卡的「个股观察」与 06 低吸的「观察标的」出现，其他栏目仍不点名。
格式：
### **板块名**（类型：回踩承接/超跌修复/突破回踩｜链条：海外链/国产链｜决策：加仓/观望｜ETF：代码 名称）
标题括号里必须带「决策：加仓/观望」（**不得出现"减仓"**）；位置合适可分批的写「决策：加仓」，还没到位只观察的写「决策：观望」；若它已跌破20日线，不要放这里。
- 逻辑：一句话说清为什么现在值得等（中期驱动+当前分歧，带1个数字）
- 链条：海外链还是国产链（触发条件要对应：海外链看美股龙头/费半，国产链看政策/国产替代）
- 位置：ETF 现价 X.XX 元，在 20日线 X.XX 上方/下方，离 20日高点还回撤 X%，量比 X；一句话说完
- 持仓应对：给已低吸但尚未跌破止损的人——写清"未触发失效，**继续持有**，止损看 X.XX"；若已跌破止损，说明这条不该在 06，应移到 07
- 观察标的：采用【个股观察 PK 结果】里选股裁判给该板块的 1~2 只（代码+名称+今日涨跌+一句为什么是它+观察/失效条件），无则「暂无」；标注「观察参考，不构成买卖建议」
- 触发：给还没买的人——用 ETF 价位写，如"ETF 回踩 20日线 X.XX 不破且主力净流出收窄至 X 亿以内""ETF 放量站上 X.XX"（带时间点+数值）
- 失效：跌破 ETF 20日线 X.XX 或 20日低点 X.XX，或主力连续流出（带阈值）
- 空间：上看到 ETF 压力位 X.XX（约 +X%）、下看支撑 X.XX（约 -X%），给出大致比例（风险收益比）
- 选股提示词（**仅当决策=加仓时**才写这一行）：120~200 字纯文本，包含板块名与子分支、今日核心数据（涨幅/主力/上涨家数/技术位）、选股硬条件（流通市值区间/20日线上方/量比/换手/5日涨幅上限/资金或催化映射）、排除项（已连续涨停/5日涨幅>25%/一字板/ST/次新）、输出格式（每只给代码、名称、现价、20日线、量比、入选理由、失效位）。格式：`- 选股提示词：<一句话正文>`

## 07 理想持仓
先一句总述（≤40字）：今天的仓位基调（如"退潮期，总仓≤6成，只守不攻"）；数据里没有用户真实持仓，**只给理想结构与仓位比例，不写"你持有多少"**。
严格按下面 5 块写，**每块标签必须用 `- **标签**：` 格式**，且每块内容**一行一个要点**（禁止把多个板块用"；"串成一大段）：
- **总仓位**：上限 X 成；一句依据（情绪/量能/涨停溢价）；降仓开关：成交<1.1万亿 或 跌停>30家 → 降到 X 成
- **进攻仓（右侧）**：来自 05 的主线，一行一个板块：`板块名 ≤X 成（决策：加仓/观望/减仓）`；单板块≤X成、合计≤Y成；给"已持有者：减/持/止损价"
- **防守仓 / 现金**：现金 ≥X 成；低波防御（银行/红利等）≤Y 成；已持有者不破20日线继续持有，高开不追
- **失效清单**：**一行一个板块，格式 `板块名：动作（价位+比例）`**，禁止用"；"把多个板块写在一起；只写今天已跌破20日线或触发失效的：
  - 半导体设备ETF：低开>2%减半，反抽不过0.807再减，止损0.764
  - 通信设备：跌破20日线减2成，止损6983
- **理想持仓表**：一行一个类别，格式 `类别：板块 X 成（决策：…）`：
  - 主线进攻：小金属 1成（决策：观望）
  - 低吸等待：个护用品 1成（决策：观望）
  - 防守/现金：现金 3成
  - 合计：≤100%（实投≤X成）

## 08 大宗与资源
数据里的 `commodity_boards`（石油/炼化/油服、煤炭、黄金/白银/贵金属、工业金属、小金属/稀土、能源金属/锂/钴、钢铁、化工化纤、航运等）和 `global_markets.futures`（WTI/布伦特/COMEX金/银/铜）是这一节的依据。
目标：**每天都能看到大宗在涨什么、为什么、能不能跟**，不能因为主线是科技就漏掉石油/黄金/锂电资源。
写法：
- 开头一句结论（≤50字）：今天大宗在交易什么（避险/供给冲击/需求复苏/涨价），哪 1~2 个方向最强，是否与科技主线争夺资金（"跷跷板"或"共振"）。
- 选 3~5 个**最强或最值得跟踪**的板块/品种（必须覆盖石油、黄金/贵金属、锂电资源/能源金属三类中至少两类；有异动就写），每个一行：
  - **板块名**（品种）：今日涨跌 + 主力今日/5日/20日 + 技术位置（在 20日线上下/量比）+ 催化（商品价格/政策/供需）+ 一句"能不能跟"（只做趋势/等回踩/不追/只是避险脉冲）
- 用商品期货价格和板块对照：如"WTI +1.2% → 石油/油服，但石化板块 -0.9% 未跟 → 未计价/不成立"。
- 如果某个大宗板块是当日涨幅第一（如小金属/电力/贵金属），要在这里点明它是**轮动/附属性质**，不是主线，不要与 05 混淆。
- 一句话写"对科技主线的影响"：大宗强是抽血（跷跷板）还是同向（再通胀利好顺周期）。
- 石油、黄金、锂电/能源金属三类**每天必须出现**（哪怕只写"走势弱、不参与"），不要省略。

## 09 趋势主线（大方向 · 月度视角）
这一节回答"未来几个月什么大方向可能真赚钱"，**不要用一天涨跌判断**，要用 3~6 个月的数据 + 消息面 + 政策面综合评分。数据里的 `long_trend` 已经给出 7 大方向的**长周期技术面**：每个方向带代表 ETF 的 60 日/120 日涨跌幅（ret60/ret120）、是否站上 60/120 日线、120 日回撤（dd120）、趋势阶段（phase：上升趋势/修复中/底部震荡/下跌趋势）和综合评分（score，0~100，越高越健康）；同时给出该方向相关板块的今日/5日/20日主力资金与涨幅（board_pct/board_main/main5/main20）和所属链条（chain）。
**必须综合三类证据给每个方向一个"综合评级"（强/中/弱）**，不能只看技术面：
1. **技术面（长周期）**：ret60/ret120 是否为正、是否站上 60/120 日线、距 120 日高点回撤多深（dd120）、phase 处于哪一段（上升趋势/修复中/底部震荡/下跌趋势）。
2. **资金面**：该方向相关板块的 20 日主力净额（board_main20）是否转正/持续流入，5 日是否同向；不要只看今日单日。
3. **消息面 + 政策面**：从 news/major_events/政策与国产替代/海外龙头（如 Anthropic/英伟达/特斯拉、MINIMAX/智谱）里找与该方向相关的**中长期**催化（产业趋势、订单、政策文件、国产替代、技术突破），不是一天的快讯；没有就写"无新增增量"。
**输出格式（每条一行，不要表格）：**
- 先一句总结（≤50字）：当前**最强的 1~2 个大方向**是什么、哪些还在**左侧磨底**。
- 然后按 `long_trend` 的 score 从高到低，**7 个方向全部列出**，每个方向一行结构化：
  `**方向名**（链条：海外链/国产链/内需）｜阶段：上升趋势/修复中/底部震荡/下跌趋势｜综合评级：强/中/弱｜证据：60日+X%/120日+X%、站上/跌破60日线、20日主力±X亿、政策/催化一句话｜确认：<什么信号说明趋势成立>｜推翻：<什么信号说明趋势破了>`
- **综合评级规则**（供你判断）：技术面（60/120日与均线）强 + 20日主力转正/持续流入 + 有政策或产业催化 → 强；只满足 1~2 条 → 中；技术面破位（跌破60日线且120日为负）+ 主力流出 → 弱。不要因为当日涨一天就升为"强"。
- 最后一行：**"本月只做哪条"**——只选 1 条**综合评级最高且技术面在上升/修复**的方向，写"只做 XX；XX/XX 继续等右侧确认，不追"。
- 长期趋势与短线不矛盾：05/06 是今天的交易，09 是未来几个月的大方向；若短线热点（如某题材）不在 09 的强方向里，要提醒"属于脉冲、不是趋势"。
- **别只看 score/60日就判死刑**：long_trend 每项还有 `ret20`（近 20 日涨跌）和 `pos120`（在 120 日区间的位置）。若 ret120 很差但 ret20 已明显转正（如 +8% 以上）且站上 60 日线，要写"左侧修复中、已出现修复迹象，等右侧确认"，综合评级给"中"而不是"弱"；反之 ret20 也为负、跌破 60 日线才给"弱"。
- 不点名 A 股个股；方向内的 ETF 可以点名（如软件ETF 159899）。

（数据缺失只在正文相关数字后面用括号写一句“xx缺失”，不单设数据边界栏目；不编造数字。）
"""


_SEC_SPLIT = re.compile(r"(?m)^(?=##\s*\d{1,2}(?!\d))")


def normalize_titles(markdown: str) -> str:
    """01 must be titled 今日推演 (定调 and 推演 are the same section now)."""
    return re.sub(r"(?m)^##\s*01\s*今日定调[^\n]*$", "## 01 今日推演", markdown)


def reorder_sections(markdown: str) -> str:
    """Ensure sections are ordered 01..10 and 01 今日定调 is displayed first.

    Tolerates '## 1 标题', '## 01 标题', '##01 标题' and removes duplicate section numbers.
    """
    text = markdown.strip()
    m = re.search(r"^#\s+.*$", text, flags=re.M)
    header = m.group(0) if m else ""
    body = text[m.end():] if m else text
    parts = _SEC_SPLIT.split(body)
    preamble = parts[0].strip() if parts else ""
    by_num: dict[int, str] = {}
    for part in parts[1:]:
        hm = re.match(r"^##\s*(\d{1,2})(?!\d)", part)
        if not hm:
            continue
        num = int(hm.group(1))
        chunk = part.rstrip()
        # Keep the longest version if the model repeats a section number.
        if num not in by_num or len(chunk) > len(by_num[num]):
            by_num[num] = chunk
    if not by_num:
        return markdown
    ordered = "\n\n".join(by_num[k] for k in sorted(by_num))
    out = (header + "\n\n" if header else "") + (preamble + "\n\n" if preamble else "") + ordered + "\n"
    return normalize_titles(out)


def build_system_prompt(ctx: dict) -> str:
    """Return the system prompt with the concrete brief/board dates filled in."""
    board = ctx.get("board_date") or "上一交易日"
    date = ctx.get("date") or ""
    suffix = ctx.get("session_cn") or "盘前"
    session = ctx.get("session") or "premarket"
    base = SYSTEM_PROMPT
    base = base.replace("数据里 board_date", f"盘面日期为 {board}")
    base = base.replace("YYYY-MM-DD（盘前）", f"{date}（{suffix}）")
    base = base.replace("YYYY-MM-DD", date)
    base = base.replace("# A股盘前简报", f"# A股{suffix}简报")
    # Inject a concrete session reminder so the model does not write "昨日" for a mid/post session.
    reminder = {
        "premarket": f"【本次为盘前简报】盘面数据是 {board} 收盘（上一交易日），今天还没开盘，主线写昨日，推演写今天开盘后；标题日期 {date}。01 的「操作清单」写\"今天开盘后要做的动作\"；06 低吸只放还能买/等触发的方向（决策加仓/观望），已跌破20日线或触发失效的放 07 理想持仓的失效清单。",
        "midday": f"【本次为午盘简报】现在是 {ctx.get('brief_time')}，上午已收盘；盘面数据是今日上午的半日数据（board_date={board}）。所有栏目一律写\"今日上午\"的数据与主线（不要写\"昨日\"）；01 的「今日推演」写下午推演，01 的「操作清单」必须写成\"**下午操作**\"——下午开盘前/13:30 前该减仓、止损、还是持有，给出具体价位与比例，不能只写\"暂停/观察\"；06 只放还能买/等触发的方向（决策加仓/观望），已跌破20日线或触发失效的放 07 理想持仓失效清单；07 写下午的理想仓位结构与失效清单；标题日期 {date}。注意：amount_change 今日成交额只是半日量，按半日口径说（如\"上午成交额约X亿，按上午节奏推测全天\"），不要写\"较昨日缩量X%\"。",
        "postmarket": f"【本次为收盘简报】现在是 {ctx.get('brief_time')}，今日已收盘；盘面数据是今日完整数据（board_date={board}）。所有栏目写\"今日\"的主线与数据；01 写明日推演，操作清单写\"明日开盘后要做的动作\"；06 只放还能买/等触发的方向，已跌破20日线/失效的放 07 理想持仓失效清单；标题日期 {date}。",
        "evening": f"【本次为晚间简报】现在是 {ctx.get('brief_time')}，今日已收盘；盘面数据是今日完整数据（board_date={board}）。所有栏目写\"今日\"的主线与数据；01 写明日推演，操作清单写\"明早开盘前/开盘后要做的动作\"；06 只放还能买/等触发的方向，已跌破20日线/失效的放 07 理想持仓失效清单。此时美股尚未开盘或刚开盘：美股指数可能是上一交易日收盘值、期货是实时盘前，必须按数据时间如实写，不要写成\"隔夜收盘\"或编造美股盘中涨跌；亚太写\"今日收盘\"。标题日期 {date}。",
        "intraday": f"【本次为盘中简报】盘面为盘中数据（board_date={board}），写当前状态和下一步观察；操作清单写\"接下来半小时到收盘要做的动作\"；06 只放还能买/等触发的方向，失效的放 07；标题日期 {date}。",
    }.get(session, "")
    return base + "\n\n" + reminder if reminder else base


def _policy_doc_key(text: str) -> str:
    """Group multiple flashes about the same policy document (e.g. a local 15th-5yr plan)."""
    m = re.search(r"《([^》]{6,40})》", text)
    if m:
        return m.group(1)[:24]
    m = re.search(r"(国务院|央行|证监会|财政部|发改委|工信部|商务部|[^\s，。]{2,8}(?:政府|办公厅|部|委))", text)
    if m:
        return m.group(1) + "|" + re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]", "", text)[:16]
    return re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]", "", text)[:18]


# Macro/event keywords that usually mark a market-moving headline.
_MAJOR_PATTERNS = re.compile(
    r"PPI|CPI|PCE|非农|GDP|PMI|社零|工业增加值|固定资产投资|社融|M2|LPR|降准|降息|加息|利率决议|初请|零售销售|"
    r"国常会|政治局|中央经济工作会议|十五五|两会|证监会|央行|财政部|发改委|关税|贸易|制裁|中东|俄乌|伊朗|霍尔木兹|"
    r"FOMC|鲍威尔|美联储|欧佩克|OPEC|EIA|库存|CPI数据|财报|IPO|立案|退市|重组|停产|复产|招标|涨价|降价|"
    r"出口管制|实体清单|反倾销|补贴|专项债|特别国债|稳市|平准"
)


def _event_runup(text: str, boards: list[dict]) -> list[dict]:
    """For an event headline, attach boards named in it plus their recent run-up.

    The chat feedback: by the time a headline is out, money has often already moved.
    We expose pct5/pct20/main5/main20 so the model can flag "已抢跑" vs "未计价".
    """
    hits = []
    for r in boards:
        name = r.get("name") or ""
        if not name or len(name) < 2:
            continue
        # Match the board name or its stem (strip suffixes like 概念/产业/Ⅱ).
        stem = re.sub(r"(概念股|概念|产业|Ⅱ|Ⅲ|指数)$", "", name)
        if name in text or (len(stem) >= 2 and stem in text):
            hits.append({
                "name": name,
                "pct5": r.get("pct5"), "pct20": r.get("pct20"),
                "main5": r.get("main5"), "main20": r.get("main20"),
                "pct": r.get("pct"),
            })
    return hits[:4]


def _major_events(news: list[dict], boards: list[dict] | None = None) -> list[dict]:
    """Rank headlines by newsworthiness: source-ranked important flag + multi-source echo + keywords."""
    # Normalise the text so the same headline from different sources merges.
    def norm_key(text: str) -> str:
        return re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]", "", text)[:26]

    buckets: dict[str, dict] = {}
    for it in news:
        text = str(it.get("text") or "").strip()
        if not text:
            continue
        key = norm_key(text)
        # Skip trivial corporate notices that are noise for a sector brief.
        if re.search(r"^(?:某|.*公告).{0,6}(?:股票交易异常波动|高管辞职|董事会决议)", text):
            continue
        score = 0
        if it.get("important"):
            score += 3
        score += int(it.get("hot") or 0)
        if _MAJOR_PATTERNS.search(text):
            score += 2
        if "政策" in (it.get("topics") or []):
            score += 1
        # Major indices / commodities named explicitly.
        if re.search(r"(上证|深成|创业板|科创50|沪深300|纳指|标普|道指|费半|美元指数|美债|黄金|原油|布伦特|铁矿石)", text):
            score += 1
        b = buckets.get(key)
        if b is None:
            buckets[key] = {"text": text, "time": it.get("time", ""), "sources": {it.get("source", "")},
                            "score": score, "topics": list(it.get("topics") or []),
                            "important": bool(it.get("important"))}
        else:
            b["sources"].add(it.get("source", ""))
            b["score"] = max(b["score"], score) + 1  # cross-source echo bonus
            if it.get("important"):
                b["important"] = True
            for tp in it.get("topics") or []:
                if tp not in b["topics"]:
                    b["topics"].append(tp)
    ranked = sorted(buckets.values(), key=lambda x: (-x["score"], x["time"]), reverse=False)
    # Stable: first by score desc, then time desc
    ranked.sort(key=lambda x: (-x["score"], x["time"]), reverse=False)
    ranked.sort(key=lambda x: (-x["score"], x["time"]))
    out = []
    for r in ranked[:25]:
        entry = {"time": r["time"], "text": r["text"][:140], "sources": sorted(s for s in r["sources"] if s),
                 "topics": r["topics"], "score": r["score"], "important": r["important"]}
        if boards:
            entry["boards"] = _event_runup(r["text"], boards)
        out.append(entry)
    return out


def _clean_news(news: list[dict], industries: list[dict], focus: list[dict]) -> list[dict]:
    """Policy items first (deduped by document), then board-hit news, then the rest."""
    names = {r["name"] for r in industries} | {r["name"] for r in focus}
    policy, strong, weak = [], [], []
    seen_policy: dict[str, dict] = {}
    for item in news:
        text = item.get("text", "")
        hit = next((n for n in names if n and n in text), None)
        entry = {"time": item.get("time"), "source": item.get("source"), "text": text[:260],
                 "topics": item.get("topics") or [], "board": hit, "url": item.get("url", "")}
        if "政策" in entry["topics"]:
            key = _policy_doc_key(text)
            if key in seen_policy:
                # Keep the longest description of the same document, but note every source.
                if len(entry["text"]) > len(seen_policy[key]["text"]):
                    entry["sources"] = sorted({seen_policy[key]["source"], entry["source"]})
                    seen_policy[key].update(entry)
                else:
                    seen_policy[key].setdefault("sources", [seen_policy[key]["source"]])
                    if entry["source"] not in seen_policy[key]["sources"]:
                        seen_policy[key]["sources"].append(entry["source"])
            else:
                seen_policy[key] = entry
                policy.append(entry)
        elif hit or entry["topics"]:
            strong.append(entry)
        else:
            weak.append(entry)
    return (policy[:20] + strong[:35] + weak[:8])[:60]


def _divergence(rows: list[dict]) -> dict:
    """Price-up/money-out and price-down/money-in boards."""
    up_money_out = [r for r in rows if r.get("pct", 0) > 0 and r.get("main", 0) < 0]
    down_money_in = [r for r in rows if r.get("pct", 0) < 0 and r.get("main", 0) > 0]
    up_money_out.sort(key=lambda r: r.get("main", 0))
    down_money_in.sort(key=lambda r: -r.get("main", 0))
    return {
        "price_up_money_out": [{k: r.get(k) for k in ("name", "pct", "pct5", "main", "main5")} for r in up_money_out[:6]],
        "price_down_money_in": [{k: r.get(k) for k in ("name", "pct", "pct5", "main", "main5")} for r in down_money_in[:6]],
    }


def _leader_concentration(industries: list[dict], concepts: list[dict]) -> list[dict]:
    """Leaders that appear on multiple top boards (single-stock-driven boards)."""
    counts: dict[str, list[str]] = {}
    for row in industries + concepts:
        leader = str(row.get("leader") or "").strip()
        if not leader:
            continue
        counts.setdefault(leader, []).append(row.get("name", ""))
    ranked = sorted(counts.items(), key=lambda kv: -len(kv[1]))
    return [{"leader": name, "boards": boards[:6], "count": len(boards)} for name, boards in ranked if len(boards) >= 2][:8]


def _tech_block(tech_map: dict, focus: list[dict], industries: list[dict]) -> dict:
    """Keep indicators only for boards the model is likely to write about.

    Covers focus concepts, consumer boards, and the day's biggest movers so the prompt
    stays compact while still giving technical context for every candidate.
    """
    names = {r["name"] for r in focus}
    names |= {r["name"] for r in sorted(industries, key=lambda r: -abs(r.get("pct", 0)))[:24]}
    names |= {r["name"] for r in sorted(industries, key=lambda r: -abs(r.get("main", 0)))[:12]}
    # Include every industry/concept that has technicals and is in the top movers already computed.
    out = {}
    for name in sorted(names):
        ind = tech_map.get(name)
        if ind:
            out[name] = ind
    return out


def _lowbuy_candidates(rows: list[dict]) -> list[dict]:
    """Low-buy candidates: two kinds, not only "20-day money still positive".

    A) 回踩承接: 20-day main inflow positive, 5-day not overheated, today not freefalling.
    B) 资金反转/启动: 20-day still negative BUT today's main inflow turns strongly positive
       (>= 10亿) AND there is at least one confirmation of price/breadth (5-day inflow
       turned positive, or up-ratio >= 50%, or today's pct >= 0). A single-day inflow
       with falling price and breadth < 50% is treated as a 对倒/脉冲, not a reversal
       (this is what put 预制菜 into 06 on 12-23 and it fell the next day).
    """
    picked_a, picked_b, seen = [], [], set()
    for r in rows:
        if r.get("name") in seen:
            continue
        seen.add(r.get("name"))
        main20 = r.get("main20") or 0
        main5 = r.get("main5") or 0
        main = r.get("main") or 0
        pct5 = r.get("pct5") or 0
        pct = r.get("pct") or 0
        up, total = r.get("up") or 0, r.get("total") or 0
        up_ratio = (up / total) if total else 0.0
        league = r.get("leader_pct") or 0
        # 妖股带板：领涨股涨停/大涨而板块家数没跟上（<35%）→ 不是趋势，不进低吸
        if league >= 9.5 and total and up_ratio < 0.35:
            continue
        if pct5 > 12 or pct < -6:
            continue
        if main20 > 0 and pct5 <= 6:
            picked_a.append(r)
        elif main20 <= 0 and main >= 10:
            # 需要"连续两日资金确认"或"家数过半/收涨"，单日脉冲只标观察
            confirmed = (main5 > 0) or (up_ratio >= 0.5) or (pct >= 0)
            r2 = dict(r)
            r2["lb_type"] = ("资金反转（20日仍负、今日主力转正、5日转正/家数确认）" if confirmed and main5 > 0
                             else ("资金反转（20日仍负、今日主力转正）" if confirmed
                                   else "单日脉冲（仅资金、价与家数未确认，只观察）"))
            r2["reversal_confirmed"] = bool(confirmed)
            r2["needs_second_day"] = bool(confirmed and main5 <= 0)
            picked_b.append(r2)
    picked_a.sort(key=lambda r: -(r.get("main20") or 0))
    # Rank reversals by "quality": 5-day inflow also turned positive > breadth > today pct,
    # so a 软件/AI应用-style turn (main5>0) is never crowded out by single-day money pumps.
    def _quality(r: dict) -> tuple:
        return (
            bool(r.get("reversal_confirmed")),
            (r.get("main5") or 0) > 0,
            ((r.get("up") or 0) / (r.get("total") or 1)) if r.get("total") else 0,
            r.get("main") or 0,
        )
    picked_b.sort(key=_quality, reverse=True)
    # Keep 8 A + 4 B, but reserve slots for tech/AI names because they are the frequent
    # mainline candidates and were being crowded out by 机器人/新能源车/比亚迪 runs.
    tech_b = [r for r in picked_b if any(k in r["name"] for k in (
        "软件", "AI", "人工智能", "智谱", "Kimi", "DeepSeek", "AIGC", "大模型", "传媒", "游戏", "数据要素", "云计算"))]
    others_b = [r for r in picked_b if r not in tech_b]
    out = picked_a[:8] + tech_b[:3] + others_b[:5]
    slim = []
    for r in out:
        slim.append({k: r.get(k) for k in ("name", "pct", "pct5", "pct20", "main", "main5",
                                            "main20", "up", "total", "lb_type",
                                            "reversal_confirmed", "needs_second_day") if k in r})
    return slim[:16]


def _style_block(ctx: dict) -> dict:
    """Relative strength of large/small cap and dividend indices from history."""
    out = {}
    idx = ctx.get("indices_style") or {}
    if idx:
        out = idx
    return out


def sanitize_context(ctx: dict) -> dict:
    industries = ctx.get("industries") or []
    concepts = ctx.get("all_concepts") or []
    focus = ctx.get("focus_concepts") or []
    ind_sorted = sorted(industries, key=lambda r: -r.get("pct", 0))
    con_sorted = sorted(concepts, key=lambda r: -r.get("pct", 0))
    by_main = sorted(industries, key=lambda r: -r.get("main", 0))
    by_main5 = sorted(focus, key=lambda r: -r.get("main5", 0))
    con_main5 = sorted(concepts, key=lambda r: -r.get("main5", 0))

    def slim(row: dict) -> dict:
        keys = ("name", "pct", "pct5", "main", "main5", "main20", "up", "total", "leader", "leader_pct")
        return {k: row[k] for k in keys if k in row}

    market = {k: v for k, v in (ctx.get("market") or {}).items() if k != "top_streaks"}
    return {
        "date": ctx["date"],
        "session": ctx.get("session"),
        "session_cn": ctx.get("session_cn"),
        "generated": ctx["generated"],
        "brief_time": ctx.get("brief_time"),
        "board_date": ctx.get("board_date"),
        "indices": ctx.get("indices"),
        "indices_style": _style_block(ctx),
        "market": market,
        "amount_change": ctx.get("amount_change"),  # 两市成交额及环比（有历史快照时才有）
        "top_streaks": ((ctx.get("market") or {}).get("top_streaks") or [])[:8],
        "zt_by_industry": ((ctx.get("market") or {}).get("zt_by_industry") or [])[:8],
        "promotion": (ctx.get("market") or {}).get("promotion"),
        "yesterday_premium": (ctx.get("market") or {}).get("yesterday_premium"),
        "yesterday_red_rate": (ctx.get("market") or {}).get("yesterday_red_rate"),
        "yesterday_limit_up_rate": (ctx.get("market") or {}).get("yesterday_limit_up_rate"),
        "industries_top": [slim(r) for r in ind_sorted[:12]],
        "industries_bottom": [slim(r) for r in ind_sorted[-8:][::-1]],
        "industries_main_in": [slim(r) for r in by_main[:8]],
        "industries_main_out": [slim(r) for r in by_main[-8:][::-1]],
        "focus_concepts": [slim(r) for r in focus],
        "consumer_boards": [slim(r) for r in (ctx.get("consumer_boards") or [])],
        "regional_boards": [slim(r) for r in (ctx.get("regional_boards") or [])],
        "commodity_boards": [slim(r) for r in (ctx.get("commodity_boards") or [])],
        "mainline_rank": ctx.get("mainline_rank") or [],
        "single_leader_warnings": ctx.get("single_leader_warnings") or [],
        "team_volume": ctx.get("team_volume") or {},
        "long_trend": ctx.get("long_trend") or [],
        "focus_main5_top": [slim(r) for r in by_main5[:10]],
        "concepts_top": [slim(r) for r in con_sorted[:15]],
        "concepts_bottom": [slim(r) for r in con_sorted[-8:][::-1]],
        "concepts_main5_top": [slim(r) for r in con_main5[:10]],
        "concepts_main5_bottom": [slim(r) for r in con_main5[-8:][::-1]],
        "divergence": _divergence(industries + focus),
        "technicals": _tech_block(ctx.get("technicals") or {}, focus, industries),
        "flow_signals": ctx.get("flow_signals") or {},
        "lowbuy_candidates": _lowbuy_candidates(industries + focus + concepts + (ctx.get("consumer_boards") or [])),
        "lowbuy_stocks": ctx.get("lowbuy_stocks") or {},
        "lowbuy_etfs": ctx.get("lowbuy_etfs") or {},
        "mainline_stocks": ctx.get("mainline_stocks") or {},
        "stock_techs": ctx.get("stock_techs") or {},
        "leader_concentration": _leader_concentration(industries, focus),
        "news": _clean_news(ctx.get("news") or [], industries, focus),
        "major_events": _major_events(ctx.get("news") or [], industries + focus),
        "diff_prev_date": (ctx.get("diff") or {}).get("prev_date"),
        "diff": _diff_small(ctx, industries, focus),
        "global_markets": _clean_global(ctx.get("global_markets") or {}),
        "prev_brief": _prev_brief_check(ctx),
        "retro": ctx.get("retro") or {},
        "errors": ctx.get("errors") or [],
        "missing_focus": ctx.get("missing_focus") or [],
    }


_US_CHAIN_CACHE: dict | None = None


def _load_us_chain() -> dict:
    """Load cached US-company -> A-share upstream/downstream pools (us_chain.json)."""
    global _US_CHAIN_CACHE
    if _US_CHAIN_CACHE is not None:
        return _US_CHAIN_CACHE
    try:
        from pathlib import Path
        path = Path(__file__).resolve().parent / "us_chain.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data.pop("_note", None)
        _US_CHAIN_CACHE = data
    except Exception:  # noqa: BLE001
        _US_CHAIN_CACHE = {}
    return _US_CHAIN_CACHE


def _us_chain(symbol: str | None) -> list[dict]:
    """Compact chain for one US symbol: [{segment, stocks: [...]}] (stocks as 'code name')."""
    if not symbol:
        return []
    row = _load_us_chain().get(str(symbol).upper())
    if not row:
        return []
    return [{"segment": seg.get("segment", ""), "stocks": seg.get("stocks") or []}
            for seg in row.get("chain") or []]


def _clean_global(gm: dict) -> dict:
    """Compact cross-asset block for the prompt."""
    if not gm:
        return {}
    out = {
        "futures": [{"name": f["name"], "price": f["price"], "pct": f["pct"]} for f in (gm.get("futures") or [])],
        "indices": [{"name": i["name"], "price": i["price"], "pct": i["pct"]} for i in (gm.get("indices") or [])],
        "asia_peers": [{"name": a["name"], "price": a["price"], "pct": a["pct"]} for a in (gm.get("asia_peers") or [])],
        "bonds": gm.get("bonds") or {},
        "fx": gm.get("fx") or {},
        "calendar": gm.get("calendar") or {},
        "index_flow": gm.get("index_flow") or [],
        "market_flow": gm.get("market_flow") or {},
        "margin": gm.get("margin") or {},
        "etf_shares": gm.get("etf_shares") or {},
        "us_leaders": [{"symbol": u["symbol"], "name": u["name"], "pct": u["pct"],
                        "boards": u.get("boards") or [],
                        "a_share_chain": _us_chain(u.get("symbol"))}
                       for u in (gm.get("us_leaders") or [])],
        "hk_tech": [{"symbol": u["symbol"], "name": u["name"], "pct": u["pct"],
                     "boards": u.get("boards") or []}
                    for u in (gm.get("hk_tech") or [])],
        "unavailable": [{"name": n, "note": note} for n, note in (gm.get("unavailable") or [])],
    }
    return out


def _prev_brief_check(ctx: dict) -> dict:
    """Compare today's data against the previous brief's watch items and call."""
    prev = ctx.get("prev_brief") or {}
    if not prev:
        return {}
    return prev


def _diff_small(ctx: dict, industries: list[dict], focus: list[dict]) -> dict:
    """Keep only diff entries for boards that matter (top/bottom movers + focus)."""
    diff = ctx.get("diff") or {}
    if not diff.get("prev_date"):
        return {}
    keep = {r["name"] for r in sorted(industries, key=lambda r: -abs(r.get("pct", 0)))[:15]}
    keep |= {r["name"] for r in focus}
    merged = {}
    for source in ("industries", "concepts"):
        for name, values in (diff.get(source) or {}).items():
            if name in keep:
                merged[name] = values | {"scope": source}
    return merged


def _role_model(cfg: dict, role: str) -> str:
    """Resolve the model for a role; falls back to the main model."""
    models = cfg.get("models") if isinstance(cfg.get("models"), dict) else {}
    return str((models.get(role) or cfg.get("model") or "")).strip()


def _is_qwen_thinking_model(name: str) -> bool:
    low = (name or "").lower()
    return "qwen3.8" in low or "qwen3.9" in low or "qwen3-" in low


def _chat(cfg: dict, messages: list[dict], max_tokens: int = 16000, timeout: int = 180,
          model: str | None = None, role: str = "") -> str:
    """One chat completion via curl, retrying once with a doubled token budget on truncation."""
    import sources  # local import to avoid a module cycle at import time
    import tempfile
    from pathlib import Path

    use_model = model or cfg.get("model") or ""
    url = cfg["base_url"] + "/chat/completions"
    body = {
        "model": use_model,
        "messages": messages,
        "temperature": 0.3,
        "max_tokens": max_tokens,
    }
    # Qwen3.x: allow toggling thinking (default on) so cheap roles do not burn reasoning tokens.
    if _is_qwen_thinking_model(use_model) and cfg.get("enable_thinking") is not None:
        body["enable_thinking"] = bool(cfg["enable_thinking"])

    def _run(req_body: dict) -> tuple[str, str, int]:
        with tempfile.TemporaryDirectory() as tmp:
            key_file = Path(tmp) / "key.txt"
            body_file = Path(tmp) / "body.json"
            key_file.write_text(f"Authorization: Bearer {cfg['api_key']}\nContent-Type: application/json\n", encoding="utf-8")
            body_file.write_text(json.dumps(req_body, ensure_ascii=False), encoding="utf-8")
            raw = sources.http_with_files(url, body_file, key_file, timeout=timeout, tries=2)
        payload = json.loads(raw.decode("utf-8", "replace"))
        if "error" in payload and not payload.get("choices"):
            detail = json.dumps(payload["error"], ensure_ascii=False)[:400]
            raise RuntimeError(f"API error: {detail}")
        choice = payload["choices"][0]
        content = (choice.get("message") or {}).get("content") or ""
        used_tok = int(payload.get("usage", {}).get("completion_tokens") or 0)
        print(f"[llm] role={role or 'chat'} model={use_model} max_tokens={req_body.get('max_tokens')} "
              f"completion_tokens={used_tok} finish={choice.get('finish_reason')}", flush=True)
        return content.strip(), str(choice.get("finish_reason") or ""), used_tok

    text, finish, used = _run(body)
    if (not text) or (finish == "length" and text):
        body["max_tokens"] = min(32000, int(body["max_tokens"] * 2))
        text2, finish2, used2 = _run(body)
        if text2:
            text, finish, used = text2, finish2, used2
    if not text:
        raise RuntimeError(f"model returned empty content (finish={finish}, completion_tokens={used})")
    if finish == "length":
        raise RuntimeError(f"model output still truncated at max_tokens={body['max_tokens']} (completion_tokens={used})")
    return text


# ---------------------------------------------------------------------------
# Shared analyst rules: every parallel role follows the same evidence discipline
# and the same compact output shape so the judge/writer can merge them reliably.
ANALYST_RULES = """通用规则（所有角色都必须遵守）：
1. 只用给定 JSON 数据里出现的数字与事实；字段缺失/为 null 就写"缺失"，严禁编造、严禁凭记忆补数字。
2. 每条结论必须带数字，格式：事实数字 → 含义 → 对交易的影响（一两句说完）；不要堆砌大段数据。
3. 必须标注证据强度：【强】= 今日/5日/20日资金与涨幅同向且家数过半；【中】= 部分同向或只有单日数据；【弱】= 仅题材/情绪/单边数据。
4. 必须区分"已反映/已抢跑"（该板块前一交易日已涨或主力已流入）与"未计价"（还没动），用前一交易日涨跌幅与主力净流入验证。
5. 禁止空话（值得关注/基本面良好/需观察/建议谨慎/优先观察/不排除/不排除等）；禁止英文指标名（用20日线/60日线/20日高点/20日低点/布林位置/量比）；禁止写完整简报的 Markdown 大标题。
6. A股个股只在 05 的「个股观察」与 06 的「观察标的」里出现（只能用 mainline_stocks / lowbuy_stocks 候选池，标观察参考）；其他位置一律写板块名，不点名个股。美股龙头可以点名。
7. 观点冲突时相信数据；不要为了显得有深度而硬凑不存在的逻辑，逻辑不成立就直说"不成立"。
8. 必须查看 `retro`（上期预测对照与统计）：如果历史统计显示某类决策或某类低吸胜率偏低，今天的判断要主动修正，不能重复同样的偏差；不要因为上期看错就反向硬拗，要用今天的数字说话。
"""

NEWS_PROMPT = """你是消息面/政策研究员（第1轮·并行角色之一）。你的任务是只看消息与政策，不看技术图形，输出"哪些消息真正影响A股板块"。可引用数据里的 major_events、news（含 topics）、policy 条目。

严格按下面模板输出（纯文本要点，700~1000字）：

【一、最重要事实 Top 4~7（将进入 02 重要大事）】
- [重要性 高/中/低] 事实一句话（来源）｜加粗板块名：传导路径（盈利/估值/情绪）｜是否已反映：用该板块前一交易日涨跌幅与主力净流入数字验证 → 已抢跑 或 未计价

【二、政策解读（3~4条，并入 02 重要大事）】
- 【板块·利好/利空·强/中/弱·情绪/中期】结论一句话
- 依据：层级（顶层定调/部委细则/地方执行）· 有无增量（新提法/资金工具/范围升级；无增量就写"无增量"）· 阶段（表态/落地/细则）· 预期差（市场计价了什么 vs 新增量）· 直接/间接受益方与承压方 · 跟踪节点（1个）
- 关联弱就直说"与A股关联弱，不构成交易催化"

【三、美股龙头消息面联动】
- 点名 us_leaders 里与消息相关的龙头（可点名，如英伟达/美光/特斯拉），写：消息→美股龙头→A股对应板块（参考 a_share_chain 环节）；标已反映/未计价

【四、消息面结论与风险】
- 哪条消息是今日最强催化、哪条最可能被"高开兑现"；消息面证伪条件（时间+阈值）

"""
TECH_PROMPT = """你是技术面与资金面研究员（第1轮·并行角色之一）。只看数据里的 technicals、flow_signals、main/main5/main20、pct5/pct20、market 与涨停数据，不看新闻，输出"盘面结构 + 技术位 + 资金性质"。可引用【消息面】笔记但不要复述新闻。

严格按下面模板输出（纯文本要点，700~1000字）：

【一、盘面与情绪定位】
- 涨停/跌停、最高连板、晋级率、昨日涨停溢价、红盘率、涨停行业分布、两市成交额与环比 → 情绪周期定位（冰点/启动/发酵/高潮/退潮）+ 切换阈值（时间+数值）

【二、资金流向结构（flow_signals 四类）】
- 持续净流入（今日/5日/20日同正）：板块名 + 三个数字 + 证据强度
- 试探（单日流入、20日为负）：
- 高位兑现（今日流出、20日仍正）：
- 价涨钱走（涨幅大、资金流出，拥挤）：
- 结论：钱是"今天才来"还是"持续在买"？哪几个板块属于派发？

【三、强侧主线候选（2~3个，满足价、量、资金同向）】
每个板块一行：板块名｜今日/5日/20日涨幅｜主力今日/5日/20日｜上涨家数｜站上20日线/60日线？｜布林位置与带宽｜20日回撤｜量比｜支撑位/压力位（写具体数字）｜证据强度【强/中/弱】

【四、左侧低吸候选（1~2个）】
每个板块一行：板块名｜20日主力｜5日/20日涨幅｜当前在20日线上下｜距20日高点回撤｜量比｜触发阈值｜失效阈值｜支撑位

【五、明日两个关键观察点（时间+数值阈值）】

"""

US_CHAIN_PROMPT = """你是跨市场研究员（第1轮·并行角色之一）。只看数据里的 global_markets（us_leaders、futures、indices、bonds、fx、asia_peers、hk_tech），看隔夜外盘与美股/港股龙头如何传导到A股。美股/港股龙头可点名，A股不点名个股（除 a_share_chain 公司池按模板照抄）。

严格按下面模板输出（纯文本要点，700~1000字）：

【一、美股龙头异动 Top 3~5（按对A股传导强度排序，不按涨幅）】
每只一行：龙头名称与涨跌%（原因：业绩/指引/产品/评级/宏观）｜传导路径（盈利/估值/情绪）｜A股对应板块｜是否已反映（A股对应板块前一交易日涨跌与主力资金数字验证）｜证据强度【强/中/弱】

【二、美股龙头 → A股上下游公司池（引用 a_share_chain）】
每只选中龙头一行：龙头（涨跌%）→ 环节1：代码 名称、…；环节2：代码 名称、…（照抄数据，标"观察参考，不构成买卖建议"）；优先挑异动最大的 2~3 只展开，不超过 4 只

【三、港股大模型/科技与AI应用映射】
- 恒生科技与 hk_tech 里异动最大的 1~2 只（腾讯/阿里/百度/快手/商汤/范式智能等）＋ Anthropic 等大模型美股：写涨跌与对 A 股 AI应用/软件/传媒/数据要素 的映射，标已抢跑/未计价

【四、隔夜外盘六行（每行≤60字：指标+数值变化+传导路径+是否已反映+反例）】
- 美债/利差：…
- 原油：…
- 黄金/铜：…
- 美元/A50/恒指期货：…
- 美股/费半：…
- 亚太（KOSPI/日经/台湾加权）：…
每行写到受益/承压板块必须写具体板块名，并用 **利好** / **利空** 标在板块名前。

【五、跨市场结论】
- 明天 A 股开盘最可能受哪 2~3 条外部因素驱动；哪些是反例/变量

"""

FLOW_PROMPT = """你是资金面与仓位结构研究员（第1轮·并行角色之一）。只看资金相关字段：industries/concepts 的 main/main5/main20、flow_signals、global_markets.index_flow / market_flow / margin / etf_shares、market（涨跌家数/涨停跌停/连板/晋级率）、indices_style 与 ETF 锚。不看新闻叙事，输出"钱从哪里来、往哪里去、能持续多久"。

严格按下面模板输出（纯文本要点，700~1000字）：

【一、全市场资金水位】
- 三大指数/行业汇总主力净额（今日/5日/20日）、融资余额环比、宽基ETF份额变化 → 判断是增量、存量还是减量博弈（证据强度【强/中/弱】）
- 涨跌家数、涨停/跌停、最高连板、晋级率、昨日涨停溢价 → 情绪温度与所处周期

【二、钱在板块间怎么切】
- 今日净流入前3与净流出前3（附5日/20日方向）→ 是高低切换、主线聚焦还是单日脉冲
- 哪些板块是"持续净流入"（今日/5日/20日同正）、哪些是"高位兑现"（今日流出但20日仍正）、哪些是"价涨钱走"（拥挤）

【三、资金对主线/低吸的约束】
- 对今天最强的 2~3 个候选主线：资金能否支撑继续走强（5日/20日是否同向、单日占比是否过高）
- 对低吸候选：哪些是真承接（回调缩量、5日/20日未派发），哪些是接飞刀（20日持续流出且今日无回流）

【四、资金面结论与风险】
- 一句话：今天钱最认哪条线、最不认哪条线；什么资金阈值出现就说明判断失效（时间点+数值）

"""

RETRO_PROMPT = """你是复盘研究员（第1轮·并行角色之一）。只看数据里的 `retro`（上期预测 vs 次日实际、按决策分组的胜率、低吸与个股次日表现、历史教训）以及 `prev_brief`，不看今天新闻。

严格按下面模板输出（纯文本要点，500~800字）：

【一、上一期预测兑现情况】
- 逐条对照 retro.evaluated：主线的 决策（加仓/观望/减仓）与次日实际涨跌是否一致；低吸板块 ETF 次日涨跌、是否跌破20日线；观察个股次日涨跌与相对指数超额
- 点名兑现最典型的1条与偏差最大的1条，带具体数字

【二、系统性偏差诊断】
- 结合 retro.stats：加仓/观望/减仓哪类胜率高/低；低吸次日胜率与均值；个股相对指数超额；给出最可能的原因（如高估延续性、追高、忽视事件风险、低吸过早等）
- 如果统计样本 n<4 或为空，直接写"样本不足，暂不形成统计结论"

【三、今天的修正清单（可执行）】
- 3~4 条针对今天的具体纪律：例如"加仓决策需同时满足…否则降为观望""低吸需等ETF回踩20日线不破"等；必须结合今天数据中同类信号来写
- 提醒上期教训（retro.lessons）里哪一条今天仍然适用

"""

REDTEAM_PROMPT = """你是红队证伪官（第3轮·并行角色）。你的唯一任务是挑战当前多空辩论中可能形成的共识：找出被忽略的反面证据、被过度解读的资金/技术信号、以及会让今天判断整体出错的尾部风险。

输入包含：原始数据、第1轮分析师笔记、多头与空头第1轮立论、以及 retro 复盘教训。
严格按下面模板输出（纯文本要点，600~900字）：

【一、共识盲点（逐条挑 2~3 个最容易被忽视的反面证据）】
- 哪个板块/方向的多头证据可能是"对倒/单日脉冲/已计价"？用数据数字反驳
- 哪个风险被两头同时低估（例如事件、流动性、拥挤度、外围映射）？

【二、证据强度复核】
- 指出 1~2 处引用数据但不支持结论、或把缺失字段当利好/利空的推理

【三、复盘教训是否被重复】
- 对照 retro.stats/lessons，今天的判断是否在重复历史高胜率/低胜率偏差？

【四、如果今天只能保留一个最稳健的结论】
- 写一句最有把握的结论 + 一个最容易错的结论（带证伪阈值）

"""

REDTEAM_CHECKLIST = "红队证伪官只负责挑战共识、找盲点，不负责重新裁决；主裁判必须逐条回应红队质疑是否成立。"


TREND_PROMPT = """你是中长期趋势研究员（第1轮·并行角色之一，负责 09 趋势主线）。只看数据里的 `long_trend`（7 大方向的 60/120 日 ETF 技术面 + 板块 20 日资金 + 链条）、`news`、`major_events`、`policy` 与 `global_markets`（美债/费半/美股/港股龙头），**不看当天短线涨跌**，回答"未来 3~6 个月什么大方向可能真赚钱"。

严格按下面模板输出（纯文本要点，800~1100字）：

【一、7 大方向长周期排序（按综合分从高到低）】
每个方向一行：方向名（链条）｜阶段（上升趋势/修复中/底部震荡/下跌趋势）｜60日/120日涨跌与是否站上60/120日线｜近20日涨跌（ret20）｜20日主力净额｜技术面强度【强/中/弱】
- 必须全部 7 个：AI大模型/应用、人形机器人、半导体/国产替代、海外算力链、创新药/医疗、商业航天/军工、消费

【二、综合评级（每个方向：强/中/弱）】
评级规则：技术面（60/120日与均线）强 + 20日主力转正/持续流入 + 有中长期政策/产业催化 → 强；只满足 1~2 条 → 中；跌破60日线且120日为负 + 主力流出 → 弱。
每个方向必须写：评级 + 依据（技术数字 + 20日资金 + **一条政策/消息面催化**，没有就写"无新增增量"）

【三、确认与推翻信号】
- 给最强的 2 个方向写"什么信号确认趋势成立（如放量站上X、政策落地）、什么信号说明趋势破了（如跌破X、主力连续流出）"
- 给最弱的 1 个方向写"现在为什么不能碰、什么条件才转强"

【四、本月结论】
- 只选 1 条"综合评级最高且在上升/修复"的方向作为本月主做；写一句"XX等右侧确认，不追"；并提醒哪些当天短线热点不在趋势里（属于脉冲）。
- 不点名 A 股个股，可以点 ETF（如软件ETF 159899）。

"""

EVENT_PROMPT = """你是事件前瞻研究员（第1轮·并行角色之一）。只看数据里的 global_markets.calendar（今明后天的宏观数据、央行、财报、政策事件）、global_markets.us_leaders 的财报/异动与 news 里尚未发生的预告类事件，不看今日盘面涨跌。

严格按下面模板输出（纯文本要点，600~900字）：

【一、未来 1~2 天高重要性事件（按时间顺序，5星必写，3~4星挑重点）】
每条一行：时间 + 地区 + 事件 + 市场预期/前值（有就写数字）+ 对 A 股哪个板块/风格的影响路径（盈利/估值/情绪）+ 验证点（若…则…）

【二、事件 × 板块映射】
- 对每个事件：若好于预期/差于预期，分别利好与利空哪些具体板块；已公布的数据要写今值对比预期（超预期/不及预期）
- 标出其中 1~2 个最可能改变明日主线节奏的事件

【三、事件风险清单】
- 哪些事件可能放大回撤（给阈值与观察时点）；哪些已被市场计价（用板块5日/20日涨幅与主力验证）

"""

RISK_JUDGE_PROMPT = """你是首席风控官（第4轮·并行裁判之一）。你只负责风险与纪律，不做鼓励性裁决：阅读第1轮笔记、两轮多空辩论、红队证伪，对所有候选判断做压力测试。只输出风控裁决（600~900字）：

【一、最脆弱环节 Top 3】
- 今日判断中最可能出错的 3 个环节（板块/决策/时点），每个带反面证据数字与触发阈值

【二、决策胶囊复核】
- 对主裁判/多空给出的 加仓/观望/减仓 逐项复核：哪些应降级（加仓→观望、观望→减仓），为什么；宁紧勿松

【三、事件与流动性压力】
- 未来1~2天事件（calendar）对持仓决策的潜在冲击；若发生，哪个板块先受损、失效阈值是多少

【四、强制风控条款】
- 给出 2~3 条今天必须遵守的硬约束（如"高开>3%不追""跌破X减仓""10:00前不定方向"）

"""

FINAL_JUDGE_PROMPT = """你是首席策略官/终审裁判（第4轮·终审）。你会看到主裁判的裁决、首席风控官的风控复核、红队证伪官与四派选股结果。请把主裁判与风控官的分歧合并成最终裁决，只输出最终裁决（供主笔写 02~09 与 01 使用），不要写完整简报。

严格按下面模板输出（纯文本，900~1300字）：

【一、强侧主线裁决（2~3个板块）】
每个板块一小节：
- 板块名｜状态（共振/修复/脉冲）｜决策胶囊（加仓/观望/减仓，必须三选一并给一句理由；风控官要求降级且理由成立时必须降级）
- 裁判：偏多/偏空/均衡；证据更硬的一方是谁、为什么（引用两轮辩论与红队里的关键数字）
- 交锋纪要（3轮，每轮一句话：多头说…空头说…红队质疑…裁判采信…）
- 右侧风险：追高代价（数字）、承接位、失效阈值、最晚观察时点；并结合 calendar 写未来 1~2 天的事件触发

【二、左侧低吸方向（1~2个，只写还能买/等触发的，决策只能加仓或观望）】
每个：板块名｜类型（回踩承接/超跌修复/突破回踩/资金反转）｜逻辑（数字）｜位置（ETF价位/20日线/回撤/量比）｜观察标的（用选股裁判名单）｜触发｜失效｜空间（风险收益比）；风控官认为应收紧的条件要写进失效/触发
【二·五、理想持仓与失效清单】
- 总仓位上限（几成）+ 进攻/防守/现金比例 + 单板块上限 + 降仓阈值
- 已跌破20日线或触发失效的板块：逐条写"减仓/止损"价位与比例（这些不进06低吸，放07理想持仓）
【二·六、大宗与资源（1~3 句）】
- 石油/黄金/锂电资源等最强 1~2 个品种与催化；它们是轮动/附属而非主线；对科技主线的抽血或共振关系

【三、重要大事 Top 4~7】（每条：事件（来源）｜板块传导｜已抢跑/未计价）
【四、昨日A股与外盘】4~6 行（大盘/资金/融资/ETF + 隔夜外盘6行 + 美股龙头链条1~3只）
【五、政策 3~4 条】每条：【板块·利好/利空·强/中/弱·情绪/中期】结论｜依据（层级·增量·阶段·预期差·受益/承压·跟踪节点）
【六、盘面与情绪】一句话压缩
【七、今日推演】基准/乐观/悲观三情景+概率+触发条件；主线判定（延续/高开兑现/低开修复/高低切）；上期跟踪（基于 retro 实际结果写兑现/未兑现/需修正+原因，样本不足写"首期，无对照"）
【八、全局风险 2~3 条】带阈值与观察时点，纳入风控官强制条款
【九、一句话定调 + 一句话结论】定调（偏多/震荡/谨慎，≤60字）｜结论（≤40字，写最该盯的一件事及失效条件）

所有判断带数字与可观察阈值；禁止空话、禁止英文指标名；A股个股只在 05「个股观察」与 06「观察标的」出现。"""

FACTCHECK_PROMPT = """你是事实核对与一致性审查员。你会看到刚写好的简报正文与原始数据JSON（已裁剪为核对所需字段）。你不重写全文，只输出问题清单，**总输出不超过 500 字，禁止复述正文、禁止逐段点评、禁止解释推理过程**。逐条只写：位置｜错误是什么｜应改成什么。

检查项：
1. 数字与原始数据是否一致（指数/板块涨跌、主力净额、ETF价位、均线、20日高点、涨停家数等）；只列确实对不上的
2. 05/06 个股是否都来自候选池（mainline_stocks/lowbuy_stocks 的代码名单）；出现池外/编造的直接列出
3. 结构：01 是否有 一句话结论/盘面与情绪/今日推演/操作清单/全局风险；05 每卡是否有 数据/技术/资金/多头/空头/交锋/裁决/个股观察/风险；06 每块是否有 逻辑/位置/持仓应对/观察标的/触发/失效/空间 且标题带决策（只能加仓/观望）；07 是否有 总仓位/进攻仓/防守仓/失效清单/理想持仓表；08 是否有 结论+3~5个品种+石油/黄金/锂电资源至少两类；09 是否 7 大方向全列、每个有 链条/阶段/综合评级/证据/确认/推翻，且有"本月只做哪条"
4. 06 只能出现决策=加仓或观望的板块，出现"决策：减仓"或已跌破20日线板块算错（应移07）；07 失效清单是否对已跌破20日线/触发失效的板块给了明确减仓/止损价位与比例（只写"暂停/再谈"算缺失）；01 操作清单是否写清已持有者减仓与未持有者触发；是否出现英文指标名
5. 05 主线资格：出现 电力/小金属/银行/煤炭/航运/钢铁/公用事业 等卫星板块作主线卡算错（只能在08或弱侧对照）；05 板块必须来自 mainline_rank 的 eligible=true 或消费里真正走强的方向；tier=妖股题材（single_leader_risk=true）的板块不能作主线或低吸
6. 链条与妖股：05/06 每张卡是否有「链条：海外链/国产链/海外链+国产链」；若出现 single_leader_warnings 里的板块作低吸/主线算错；01 是否体现 team_volume 的放量/缩量判断（若有 vol_ratio>=1.5 必须写）
7. 操作清单动作是否说清"哪种减"（反抽减仓/破位止损/开盘处理/持有），只写"减仓"两字算不合格
8. 09 趋势主线：是否用了 long_trend 的 60/120日与 score（数字对得上）；综合评级(强中弱)是否同时有技术面+20日资金+政策/消息面依据，不能只看当天涨幅；「本月只做哪条」是否只选了一条且与评级一致

输出格式（只输出这两段，没有就省略）：
【必须修正】位置｜错误｜应改为
【建议修正】位置｜错误｜应改为
若全部通过，只输出"【通过】无需修正"。"""

REVISE_PROMPT = """你是简报主笔的修订助手。根据事实核对清单对简报正文做最小必要修正：只改被指出的错误/不一致处，保持原有结构、栏目编号与文风，不要扩写、不要删栏目。

硬约束：
- 只输出修正后的完整简报 Markdown（含标题行与 01~09），不要输出解释、不要输出核对清单
- 修正数字/个股以原始数据 JSON 为准；无法确认的数字改为保守表述或删除
- 05/06 个股必须与【个股观察 PK 结果】及候选池一致；06 价位必须用 ETF 价位
- 06 每块必须保留/补齐「持仓应对」；已跌破20日线或触发失效的，必须写明减仓/止损价位与比例，禁止用"暂停/再谈"代替动作
- 保持 01 今日推演仍在最前面；格式与加粗规则不变，01 里必须包含**操作清单**"""


def _build_retro_block(ctx: dict) -> str:
    """Compact retro context as prompt text (also reused in prompts)."""
    retro = sanitize_context(ctx).get("retro") or {}
    if not retro:
        return "无历史复盘数据（首期）。"
    return json.dumps(retro, ensure_ascii=False, separators=(",", ":"))


def _parse_retro_memo(text: str) -> str:
    """Extract the actionable correction list from the retro analyst memo."""
    if not text:
        return ""
    m = re.search(r"【三、今天的修正清单[^\n]*\n(.*?)(?=\n【|\Z)", text, flags=re.S)
    return (m.group(1) if m else text).strip()[:2000]


def _split_sections(body: str) -> dict[str, str]:
    """Split '## 01 ...' style sections into {number: text}."""
    out: dict[str, str] = {}
    for part in re.split(r"(?m)^(?=##\s)", body or ""):
        m = re.match(r"^##\s*(\d{1,2})", part)
        if m:
            out[m.group(1)] = part
    return out

DEBATE_RULE = """辩论纪律：
- 只针对数据里当日最强的 2~3 个强侧板块（若技术面笔记已给出候选，以它为准；没有就用涨幅/资金前列自行判定）。
- 每个板块单独一个小节，格式：
【板块名】观点（一句话）｜论据1（数字）｜论据2（数字）｜证据强度【强/中/弱】
- 必须引用对方观点里的具体数字做正面对撞，不能各说各话。
- 禁止空话、禁止英文指标名；不点名A股个股。"""

BULL_R1_PROMPT = """你是A股多头分析师（第2轮·立论）。只许看多，但必须用数据说话；可引用第1轮【消息面】【技术面】【美股链条】笔记，不要复述新闻。
""" + DEBATE_RULE + """
你的任务：对 2~3 个强侧板块逐个写最强看多逻辑（资金连续性、家数扩散、技术位置、催化、外盘映射），并预先说明你会如何反驳空头的两个常见质疑（拥挤度、利好已兑现）。
输出纯文本要点，每个板块 3~5 句，600~900字。"""

BEAR_R1_PROMPT = """你是A股空头/风控分析师（第2轮·立论）。只许挑刺，但必须用数据说话；可引用第1轮【消息面】【技术面】【美股链条】笔记。
""" + DEBATE_RULE + """
你的任务：对 2~3 个强侧板块逐个写最强看空逻辑（拥挤度、5日/20日资金背离、高位兑现、量价背离、技术超买、空间不足、利好已计价），指出多头最可能犯的错误（把对倒当承接、把单日脉冲当趋势、把已计价利好当增量），给出追高的具体代价与失效阈值、最晚观察时点；最后写全市场级风险 2~3 条（带阈值）。
输出纯文本要点，每个板块 3~5 句，600~900字。"""

BULL_R2_PROMPT = """你是A股多头分析师（第3轮·反驳）。你会看到自己第2轮的立论与空头第2轮的质疑。
""" + DEBATE_RULE + """
你的任务：对每个板块逐条回应空头质疑，用数据反驳（连续性、家数、量能、空间、催化时间）；承认空头最有力的一条，但说明它是否足以推翻看多逻辑；更新你的胜率判断与最关键阈值。
输出纯文本要点，每个板块 3~5 句，500~800字。"""

BEAR_R2_PROMPT = """你是A股空头/风控分析师（第3轮·反驳）。你会看到自己第2轮的立论与多头第2轮的立论。
""" + DEBATE_RULE + """
你的任务：对每个板块逐条反驳多头的回应（质疑资金对倒、单日脉冲、已计价、空间不足）；指出多头最关键的弱点或不可证伪的假设；更新你的风险判断与最关键的失效阈值。
输出纯文本要点，每个板块 3~5 句，500~800字。"""

STOCK_PICK_RULES = """选股硬规则（所有选股角色必须遵守）：
- 候选池只来自数据里的 `mainline_stocks`（主线板块成分股）与 `lowbuy_stocks`（低吸板块成分股），每个板块最多 12 只，含 code/name/pct/turnover/volume_ratio/amount/float_mv；`stock_techs` 提供这些票的现价、5/20日线、5日涨幅、20日高/低、回撤、量比。
- 只能从候选池里选，不得凭记忆编造池外股票；每个板块推荐 1~2 只，宁缺毋滥。
- 选股标准（按重要性）：①不追已连续涨停/5日涨幅>25%的（只做回踩或刚启动）；②有资金/量能确认：今日放量或量比>1，且属于资金回流/主线强分支；③技术位在20日线上方或刚站上，距离压力位还有空间；④市值适中（流通市值约 30~800 亿优先，避免超大盘和中微小盘）；⑤有逻辑映射（政策/美股龙头/板块主分支）。
- 每只票必须写：代码 名称｜今日涨跌｜量比/换手｜现价相对20日线｜5日涨幅｜推荐理由（1句，含数字）｜风险点（1句）｜建议观察区间（用现价±%或均线）。
- 全部是"观察参考，不构成买卖建议"；不做仓位/买卖指令，只给观察名单与理由。
"""

STOCK_TREND_PROMPT = """你是趋势/技术派选股分析师（第1轮·并行提名）。只从技术形态和量价角度，为给定的 2~3 个强势主线板块与 1~2 个低吸板块各挑出 1~2 只最值得跟踪的个股。
""" + STOCK_PICK_RULES + """
重点看：站上20日线、刚放量启动/回踩不破20日线、20日回撤不深、距压力位有空间；避开已经5日涨幅过大和连续涨停的。输出纯文本要点。"""

STOCK_FLOW_PROMPT = """你是资金/催化派选股分析师（第1轮·并行提名）。只从主力资金回流、板块强分支、催化（政策/美股龙头/事件）角度，为给定的强势主线与低吸板块各挑出 1~2 只最值得跟踪的个股。
""" + STOCK_PICK_RULES + """
重点看：哪只票是板块内量比/成交额居前的承接票、哪只映射最直接的催化（如美股龙头映射、政策直接受益）、是否资金反转首日刚启动。输出纯文本要点。"""

STOCK_VALUE_PROMPT = """你是稳健/风控派选股分析师（第1轮·并行提名）。从"风险收益比"与"容错"角度，为给定的强势主线与低吸板块各挑出 1~2 只最稳妥的跟踪票。
""" + STOCK_PICK_RULES + """
重点看：不追高（5日涨幅不过热）、流通市值适中、技术位离支撑近/离压力远、回撤可控；明确写出每只票的失效条件（跌破哪里）。输出纯文本要点。"""

STOCK_CATALYST_PROMPT = """你是催化与预期差派选股分析师（第1轮·并行提名）。从政策/事件/美股港股龙头映射/超跌反转首日的角度，为给定的强势主线板块与低吸板块各挑出 1~2 只最值得跟踪的个股。
""" + STOCK_PICK_RULES + """
重点看：直接受益于当日重要政策或美股龙头映射、处于资金回流首日/强分支龙头、预期差尚未被充分定价（今日涨幅尚不极端）；不要选已经兑现利好的高位票。输出纯文本要点。"""

STOCK_PK_PROMPT = """你是选股多空对决主持人（第2轮·PK质询）。你会看到四位选股分析师（趋势派/资金派/稳健派/催化派）的提名，请逐板块列出所有被提名的候选，指出：
- 同一板块里谁最硬、谁被高估（拥挤/涨幅过大/无基本面映射）；对每位提名者提出最强的一条质疑（带数字）
- 四个风格分歧最大的是哪只，分歧点是什么
输出纯文本要点（不写完整简报），供选股裁判裁决。"""

STOCK_JUDGE_PROMPT = """你是选股裁判（第3轮·优中选优）。综合四位分析师提名与 PK 质询，逐板块给出最终 1~2 只"最适合现在跟踪"的票（主线右侧、低吸左侧分别给）。
要求：
- 每只：代码 名称｜今日涨跌｜现价与20日线关系｜量比/换手｜入选理由（1句带数字）｜风险点｜观察/失效条件（用价位或均线写）｜风格标注（趋势/资金/稳健）
- 明确说明为什么淘汰其他被提名者（1句/个）；宁缺毋滥，没合适的写"暂无"
- 只从候选池选，不得编造；标明"观察参考，不构成买卖建议"
输出纯文本要点，供主笔写入 05 和 06 的"个股观察"小节。"""


JUDGE_PROMPT = """你是首席策略官/裁判（第4轮·汇总裁决）。阅读第1轮六份笔记（消息面/技术面/美股链条/资金面/事件前瞻/复盘）、多头/空头两轮辩论以及红队证伪，做最终裁决。只输出裁决内容（供主笔写 02~09 与 01 使用），不要写完整简报。必须逐条回应红队质疑是否成立，并把 retro 里的历史偏差（哪类决策/低吸历史胜率低）纳入修正。

严格按下面模板输出（纯文本，900~1300字）：

【一、强侧主线裁决（2~3个板块）】
每个板块一小节：
- 板块名｜状态（共振/修复/脉冲）｜决策胶囊（加仓/观望/减仓，必须三选一并给一句理由）
- 裁判：偏多/偏空/均衡；证据更硬的一方是谁、为什么（引用两轮辩论里的关键数字）
- 交锋纪要（3轮，每轮一句话：多头说…空头说…裁判采信…）
- 右侧风险：追高代价（数字）、承接位、失效阈值、最晚观察时点；并结合 calendar 写未来 1~2 天的事件触发（数据/财报/政策）

【二、左侧低吸方向（1~2个）】
每个：板块名｜类型（回踩承接/超跌修复/突破回踩）｜逻辑（数字）｜位置（20日线/回撤/量比）｜观察标的（可点名）｜触发｜失效｜空间（风险收益比）

【三、重要大事 Top 4~7】（每条：事件（来源）｜板块传导｜已抢跑/未计价）

【四、昨日A股与外盘】昨日A股大盘/三大指数资金流/融资余额/宽基ETF份额 3~4 行 + 隔夜外盘 6 行 + 美股头部股链条 1~3 只（含环节与公司池，标观察参考）

【二、政策 3~4 条（并入 02）】每条：【板块·利好/利空·强/中/弱·情绪/中期】结论｜依据（层级·增量·阶段·预期差·受益/承压·跟踪节点）

【六、盘面与情绪】一句话压缩（涨停/跌停、连板、晋级率、溢价、红盘率、量能环比、周期定位）

【七、今日推演（并入 01 今日定调）】基准/乐观/悲观三情景+概率+触发条件；主线判定（延续/高开兑现/低开修复/高低切）；上期跟踪（有 prev_brief 就写兑现/未兑现/需修正+原因，无则"首期，无对照"）

【八、全局风险 2~3 条（并入 01 今日定调）】（带阈值与观察时点）

【九、一句话定调 + 一句话结论】
定调（偏多/震荡/谨慎，≤60字）｜结论（≤40字，写最该盯的一件事及失效条件）

所有判断带数字与可观察阈值；禁止空话、禁止英文指标名；A股个股只在 05「个股观察」与 06「观察标的」出现。"""


def _with_rules(prompt: str) -> str:
    """Prepend the shared analyst rules once."""
    if prompt.startswith("【通用规则】"):
        return prompt
    return "【通用规则】\n" + ANALYST_RULES + "\n" + prompt


def _memo(ctx: dict, cfg: dict, prompt: str, timeout: int, label: str) -> str:
    """Run one analyst call with the full data JSON; failures return ''."""
    data = json.dumps(sanitize_context(ctx), ensure_ascii=False, separators=(",", ":"))
    try:
        return _chat(cfg, [
            {"role": "system", "content": _with_rules(prompt)},
            {"role": "user", "content": "以下是A股板块数据、隔夜外盘、美股头部股（含上下游公司池）与近24小时新闻（JSON）：\n" + data},
        ], max_tokens=14000, timeout=timeout, model=_role_model(cfg, "research"), role=label)
    except Exception as exc:  # noqa: BLE001
        print(f"[llm] role {label} failed: {exc}", flush=True)
        return ""


def _parallel(cfg: dict, jobs: list[tuple[str, str]], ctx: dict, timeout: int) -> dict[str, str]:
    """Run (label, prompt) roles concurrently."""
    import concurrent.futures as _cf
    out: dict[str, str] = {}
    try:
        with _cf.ThreadPoolExecutor(max_workers=max(1, len(jobs))) as ex:
            futs = {ex.submit(_memo, ctx, cfg, prompt, timeout, label): label for label, prompt in jobs}
            for fut in _cf.as_completed(futs):
                label = futs[fut]
                try:
                    out[label] = fut.result()
                except Exception:  # noqa: BLE001
                    out[label] = ""
    except Exception:  # noqa: BLE001
        for label, _ in jobs:
            out.setdefault(label, "")
    return out


def _exchange_memo(ctx: dict, cfg: dict, prompt: str, own: str, other: str, label: str, timeout: int) -> str:
    data = json.dumps(sanitize_context(ctx), ensure_ascii=False, separators=(",", ":"))
    try:
        return _chat(cfg, [
            {"role": "system", "content": _with_rules(prompt)},
            {"role": "user", "content": (
                "【原始数据JSON】\n" + data +
                "\n\n【你方第2轮观点】\n" + own +
                "\n\n【对方第2轮观点】\n" + other +
                "\n\n请做第3轮反驳：逐条引用对方观点里的具体数字做正面对撞，只写要点。")},
        ], max_tokens=12000, timeout=timeout, model=_role_model(cfg, "debate"), role=label)
    except Exception as exc:  # noqa: BLE001
        print(f"[llm] role {label} failed: {exc}", flush=True)
        return ""


def _stock_pick_pk(ctx: dict, cfg: dict, data: str, r1_block: str, timeout: int) -> str:
    """Parallel stock-pick PK: 4 style analysts nominate -> 2 PK challenges -> judge picks."""
    import concurrent.futures as _cf
    roles = [("趋势派", STOCK_TREND_PROMPT), ("资金派", STOCK_FLOW_PROMPT),
             ("稳健派", STOCK_VALUE_PROMPT), ("催化派", STOCK_CATALYST_PROMPT)]
    notes: dict[str, str] = {}
    user = ("【原始数据JSON（含 mainline_stocks / lowbuy_stocks / stock_techs 候选池）】\n" + data +
            "\n\n【第1轮分析师笔记】\n" + r1_block +
            "\n\n请从候选池中为强势主线板块与低吸板块各提名 1~2 只最值得跟踪的个股，写明代码/名称/理由/风险。")
    try:
        with _cf.ThreadPoolExecutor(max_workers=len(roles)) as ex:
            futs = {}
            for label, prompt in roles:
                futs[ex.submit(_chat, cfg, [
                    {"role": "system", "content": _with_rules(prompt)},
                    {"role": "user", "content": user},
                ], 8000, timeout, model=_role_model(cfg, "debate"), role=f"选股-{label}")] = label
            for fut in _cf.as_completed(futs):
                label = futs[fut]
                try:
                    notes[label] = fut.result()
                except Exception:  # noqa: BLE001
                    notes[label] = ""
    except Exception:  # noqa: BLE001
        notes = {}
    if not any(notes.values()):
        return ""
    nom_block = "\n\n".join(f"【{k}提名】\n{v}" for k, v in notes.items() if v)

    # Two independent PK interrogators: one attacks crowding/value, one attacks catalysts/flow.
    pk_prompts = [
        ("PK-A", "你是选股PK质询员A（价值与风控视角）。逐板块挑出被提名者中 拥挤/涨幅过大/无基本面映射 的票，给每位提名者一条带数字的最强质疑，并指出最值得保留的1只。"),
        ("PK-B", "你是选股PK质询员B（资金与催化视角）。逐板块挑出 资金不认/催化已计价/仅是跟风 的票，给每位提名者一条带数字的最强质疑，并指出最值得保留的1只。"),
    ]
    pks: dict[str, str] = {}
    try:
        with _cf.ThreadPoolExecutor(max_workers=2) as ex:
            futs = {}
            for label, sysmsg in pk_prompts:
                futs[ex.submit(_chat, cfg, [
                    {"role": "system", "content": _with_rules(sysmsg)},
                    {"role": "user", "content": ("【候选池数据】\n" + data + "\n\n" + nom_block +
                                                 "\n\n【PK质询总纲】\n" + STOCK_PK_PROMPT)},
                ], 6000, timeout, model=_role_model(cfg, "debate"), role=f"选股-{label}")] = label
            for fut in _cf.as_completed(futs):
                label = futs[fut]
                try:
                    pks[label] = fut.result()
                except Exception:  # noqa: BLE001
                    pks[label] = ""
    except Exception:  # noqa: BLE001
        pks = {}
    pk = "\n\n".join(f"【{k}】\n{v}" for k, v in pks.items() if v)
    try:
        pick = _chat(cfg, [
            {"role": "system", "content": _with_rules(STOCK_JUDGE_PROMPT)},
            {"role": "user", "content": ("【候选池数据】\n" + data + "\n\n" + nom_block +
                                         "\n\n【PK质询】\n" + pk + "\n\n请给最终每板块 1~2 只。")},
        ], 8000, timeout, model=_role_model(cfg, "judge"), role="选股-裁判")
    except Exception:  # noqa: BLE001
        pick = ""
    return (f"【四派提名】\n{nom_block}\n\n【PK质询】\n{pk}\n\n【选股裁判最终名单】\n{pick}").strip()


def call_llm(ctx: dict, cfg: dict, timeout: int = 180) -> str:
    """Multi-round parallel pipeline (11+ stage assembly line):

    Round 1 (parallel, 6): 消息面 / 技术面 / 美股链条 / 资金面 / 事件前瞻 / 复盘研究员.
    Round 2 (parallel, 2): 多头立论 / 空头立论.
    Round 3 (parallel, 2): 多头反驳 / 空头反驳.
    Round 3.5 (parallel, independent): 选股 PK (4提名->2质询->选股裁判) 与 红队证伪官同时跑.
    Round 4 (parallel, 2): 主裁判 + 首席风控官.
    Round 4.5: 终审裁判合并主裁/风控分歧.
    Round 5: 主笔写 7 栏简报.
    Round 5.5: 事实核对 -> 主笔最小修订 (如有问题).
    Round 6: 主编重新生成 01 今日推演并置顶.
    """
    import concurrent.futures as _cf

    # Round 1: 7 parallel analysts (all share full data). The 7th (趋势主线) reads long_trend
    # and the policy/news notes so 09 does not need a separate call later.
    r1_roles = [
        ("消息面", NEWS_PROMPT), ("技术面", TECH_PROMPT), ("美股链条", US_CHAIN_PROMPT),
        ("资金面", FLOW_PROMPT), ("事件前瞻", EVENT_PROMPT), ("复盘", RETRO_PROMPT),
        ("趋势主线", TREND_PROMPT),
    ]
    r1 = _parallel(cfg, r1_roles, ctx, timeout)
    data = json.dumps(sanitize_context(ctx), ensure_ascii=False, separators=(",", ":"))
    r1_block = "\n\n".join(f"【{k}笔记】\n{v}".strip() for k, v in r1.items() if v)

    # Round 2: bull vs bear (parallel)
    r2_user = ("【原始数据JSON】\n" + data + "\n\n" + r1_block +
               "\n\n请基于以上第1轮全部笔记（消息面/技术面/美股链条/资金面/事件前瞻/复盘/趋势主线），完成第1轮立论。")
    r2: dict[str, str] = {}
    try:
        with _cf.ThreadPoolExecutor(max_workers=2) as ex:
            fb = ex.submit(_chat, cfg, [
                {"role": "system", "content": _with_rules(BULL_R1_PROMPT)},
                {"role": "user", "content": r2_user},
            ], 12000, timeout, model=_role_model(cfg, "debate"), role="多头立论")
            fs = ex.submit(_chat, cfg, [
                {"role": "system", "content": _with_rules(BEAR_R1_PROMPT)},
                {"role": "user", "content": r2_user},
            ], 12000, timeout, model=_role_model(cfg, "debate"), role="空头立论")
            try:
                r2["多头立论"] = fb.result()
            except Exception:  # noqa: BLE001
                r2["多头立论"] = ""
            try:
                r2["空头立论"] = fs.result()
            except Exception:  # noqa: BLE001
                r2["空头立论"] = ""
    except Exception:  # noqa: BLE001
        r2 = {"多头立论": "", "空头立论": ""}

    # Round 3: rebuttals (parallel)
    r3: dict[str, str] = {}
    try:
        with _cf.ThreadPoolExecutor(max_workers=2) as ex:
            fb = ex.submit(_exchange_memo, ctx, cfg, BULL_R2_PROMPT,
                           r2.get("多头立论", ""), r2.get("空头立论", ""), "多头反驳", timeout)
            fs = ex.submit(_exchange_memo, ctx, cfg, BEAR_R2_PROMPT,
                           r2.get("空头立论", ""), r2.get("多头立论", ""), "空头反驳", timeout)
            try:
                r3["多头反驳"] = fb.result()
            except Exception:  # noqa: BLE001
                r3["多头反驳"] = ""
            try:
                r3["空头反驳"] = fs.result()
            except Exception:  # noqa: BLE001
                r3["空头反驳"] = ""
    except Exception:  # noqa: BLE001
        r3 = {"多头反驳": "", "空头反驳": ""}

    debate = (f"【多头第1轮】\n{r2.get('多头立论', '')}\n\n【空头第1轮】\n{r2.get('空头立论', '')}\n\n"
              f"【多头第2轮反驳】\n{r3.get('多头反驳', '')}\n\n【空头第2轮反驳】\n{r3.get('空头反驳', '')}")

    # Round 3.5: run stock-pick PK and red-team falsifier concurrently
    def _redteam() -> str:
        user = ("【原始数据JSON】\n" + data + "\n\n【第1轮分析师笔记】\n" + r1_block +
                "\n\n【多空两轮辩论】\n" + debate +
                "\n\n请以红队证伪官身份挑战当前共识、找盲点，按模板输出。")
        try:
            return _chat(cfg, [
                {"role": "system", "content": _with_rules(REDTEAM_PROMPT + "\n" + REDTEAM_CHECKLIST)},
                {"role": "user", "content": user},
            ], max_tokens=9000, timeout=timeout, model=_role_model(cfg, "debate"), role="红队证伪")
        except Exception as exc:  # noqa: BLE001
            print(f"[llm] role 红队证伪 failed: {exc}", flush=True)
            return ""

    stock_block, redteam = "", ""
    try:
        with _cf.ThreadPoolExecutor(max_workers=2) as ex:
            f_stock = ex.submit(_stock_pick_pk, ctx, cfg, data, r1_block, timeout)
            f_red = ex.submit(_redteam)
            try:
                stock_block = f_stock.result()
            except Exception as exc:  # noqa: BLE001
                print(f"[llm] stock pick pk failed: {exc}", flush=True)
            try:
                redteam = f_red.result()
            except Exception as exc:  # noqa: BLE001
                print(f"[llm] red team failed: {exc}", flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"[llm] round3.5 parallel failed: {exc}", flush=True)

    # Round 4: chief judge + risk judge in parallel
    common_input = ("【原始数据JSON】\n" + data + "\n\n" + r1_block + "\n\n" + debate +
                    ("\n\n【红队证伪】\n" + redteam if redteam.strip() else "") +
                    ("\n\n【个股观察 PK 结果】\n" + stock_block if stock_block.strip() else ""))
    verdict, risk_verdict = "", ""
    try:
        with _cf.ThreadPoolExecutor(max_workers=2) as ex:
            f_judge = ex.submit(_chat, cfg, [
                {"role": "system", "content": JUDGE_PROMPT},
                {"role": "user", "content": (common_input +
                                             "\n\n请给出最终裁决（供主笔撰写简报使用），并逐条回应红队质疑是否成立。")},
            ], 16000, timeout, model=_role_model(cfg, "judge"), role="主裁判")
            f_risk = ex.submit(_chat, cfg, [
                {"role": "system", "content": RISK_JUDGE_PROMPT},
                {"role": "user", "content": common_input + "\n\n请给出风控复核裁决。"},
            ], 9000, timeout, model=_role_model(cfg, "judge"), role="首席风控官")
            try:
                verdict = f_judge.result()
            except Exception as exc:  # noqa: BLE001
                print(f"[llm] role 主裁判 failed: {exc}", flush=True)
                verdict = ""
            try:
                risk_verdict = f_risk.result()
            except Exception as exc:  # noqa: BLE001
                print(f"[llm] role 首席风控官 failed: {exc}", flush=True)
                risk_verdict = ""
    except Exception as exc:  # noqa: BLE001
        print(f"[llm] round4 parallel failed: {exc}", flush=True)

    # Round 4.5: final judge merges main verdict and risk verdict
    final_verdict = verdict
    if verdict.strip() or risk_verdict.strip():
        try:
            final_verdict = _chat(cfg, [
                {"role": "system", "content": FINAL_JUDGE_PROMPT},
                {"role": "user", "content": (
                    common_input +
                    "\n\n【主裁判裁决】\n" + verdict.strip() +
                    "\n\n【首席风控官复核】\n" + risk_verdict.strip() +
                    "\n\n请合并分歧，输出最终裁决。")},
            ], max_tokens=15000, timeout=timeout, model=_role_model(cfg, "judge"), role="终审裁判")
        except Exception as exc:  # noqa: BLE001
            print(f"[llm] role 终审裁判 failed: {exc}", flush=True)
            final_verdict = verdict or risk_verdict

    # Round 5: writer
    user_content = "以下是A股板块数据、隔夜外盘、美股头部股（含上下游公司池）与近 24 小时新闻（JSON）。请按简报结构输出。\n" + data
    blocks = []
    if final_verdict.strip():
        blocks.append("【终审裁决与汇总（主笔必须遵循，与数据冲突时以数据为准）】\n" + final_verdict.strip())
    if risk_verdict.strip():
        blocks.append("【首席风控官强制条款（主笔必须落入 01 全局风险 与 05 风险行）】\n" + risk_verdict.strip())
    if r1_block:
        blocks.append("【第1轮分析师笔记】\n" + r1_block)
    if any(r2.values()) or any(r3.values()):
        blocks.append("【多空两轮辩论】\n" + debate)
    if redteam.strip():
        blocks.append("【红队证伪与修正清单（主笔必须在相关章节回应）】\n" + redteam.strip())
    if stock_block.strip():
        blocks.append("【个股观察 PK 结果（用于 05 主线与 06 低吸的'个股观察'）】\n" + stock_block.strip())
    if blocks:
        user_content += ("\n\n" + "\n\n".join(blocks) +
                         "\n\n请综合以上材料与原始数据，按系统提示的 9 个固定栏目输出最终简报 Markdown。"
                         "05 每张主线卡必须包含 数据/技术/资金/多头/空头/交锋（至少3轮，用两轮辩论的真实交锋）/裁决（含决策胶囊）/风险；"
                         "05 主线只能选 mainline_rank 里 eligible=true 的大科技子分支（电力/小金属/银行/煤炭/航运/钢铁/公用事业等卫星板块不得作主线），每卡写明所属子分支；"
                         "决策胶囊（加仓/观望/减仓）与终审裁决一致；06 低吸只放决策=加仓或观望、尚未跌破20日线的方向，每块按 逻辑/位置/持仓应对/观察标的/触发/失效/空间 写，标题带「决策：加仓/观望」，**不得在06出现减仓**；"
                         "已跌破20日线或触发失效的板块放 07 理想持仓的「失效清单」，必须写减仓/止损价位与比例，严禁只写「暂停/再谈」；"
                         "07 还要给总仓位/进攻仓/防守仓/理想持仓表（文字行，不用表格）；"
                         "08 大宗与资源必须覆盖石油、黄金/贵金属、锂电/能源金属中至少两类，写最强 3~5 个品种和能否跟；"
                         "09 趋势主线：7 大方向全部列出、按 long_trend 的 score 排序，每个方向给 链条/阶段/综合评级(强中弱)/证据(60日120日+均线+20日主力+政策催化)/确认/推翻，最后给'本月只做哪条'；必须综合技术面(60/120日)+资金面(20日主力)+消息政策面，不能只看一天涨跌；"
                         "05 每张主线卡要有「个股观察」一行、06 每块要有「观察标的」一行，都只能采用【个股观察 PK 结果】里选股裁判给出的名单（代码+名称+一句理由，标「观察参考，不构成买卖建议」），不得自己另编个股，没有就写「暂无」；01 写完后会由主编调用重新生成并置顶（含一句话结论/盘面与情绪分点/今日推演/操作清单/全局风险），操作清单必须写清已持有者减仓价与未持有者触发价。")
    body = _chat(cfg, [
        {"role": "system", "content": build_system_prompt(ctx)},
        {"role": "user", "content": user_content},
    ], max_tokens=22000, timeout=timeout, model=_role_model(cfg, "writer"), role="主笔")

    # Round 5.5: fact-check + minimal revision
    try:
        body = _factcheck_revise(body, ctx, cfg, data, final_verdict, stock_block, timeout)
    except Exception as exc:  # noqa: BLE001
        print(f"[llm] factcheck failed: {exc}", flush=True)

    # Round 6: headline editor regenerates 01 今日推演
    final = _finalize_headline(body, ctx, cfg, data, timeout)

    # Round 6.5: distill one durable self-improvement lesson for future runs.
    try:
        lesson = _distill_lesson(ctx, cfg, final, timeout)
        if lesson:
            ctx["retro_lesson"] = {"date": ctx.get("board_date") or ctx.get("date"), "lesson": lesson}
    except Exception as exc:  # noqa: BLE001
        print(f"[llm] lesson distill failed: {exc}", flush=True)
    return final


LESSON_PROMPT = """你是复盘教练。根据【上期预测 vs 实际】【历史胜率统计】与【本期简报的 05/06 决策】，提炼 1~3 条可复用的经验教训，写入未来简报的观察纪律。只写有数据支撑、可执行的规则（例如"加仓决策在X条件下历史胜率低→改为观望"），不要空泛表态。输出 120~220 字纯文本，分点用 "1. " 开头。"""


def _distill_lesson(ctx: dict, cfg: dict, body: str, timeout: int) -> str:
    retro = sanitize_context(ctx).get("retro") or {}
    if not retro or not retro.get("evaluated"):
        return ""
    sections = _split_sections(body)
    brief_tail = "\n\n".join(sections.get(k, "") for k in ("01", "05", "06"))[:5000]
    system = LESSON_PROMPT
    user = ("【上期预测 vs 实际 + 历史胜率】\n" + json.dumps(retro, ensure_ascii=False, separators=(",", ":"))[:6000] +
            "\n\n【本期简报 01/05/06】\n" + brief_tail +
            "\n\n请提炼可复用教训。")
    try:
        return _chat(cfg, [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ], max_tokens=1500, timeout=timeout, model=_role_model(cfg, "research"), role="复盘教训").strip()
    except Exception as exc:  # noqa: BLE001
        print(f"[llm] role 复盘教训 failed: {exc}", flush=True)
        return ""


def _factcheck_payload(ctx: dict) -> str:
    """Compact data slice for the fact-checker: numbers it actually needs, not all 110k chars."""
    full = sanitize_context(ctx)
    keep = {
        "date": full.get("date"), "board_date": full.get("board_date"),
        "indices": full.get("indices"), "market": full.get("market"),
        "amount_change": full.get("amount_change"),
        "industries_top": full.get("industries_top"), "industries_bottom": full.get("industries_bottom"),
        "industries_main_in": full.get("industries_main_in"), "industries_main_out": full.get("industries_main_out"),
        "focus_concepts": full.get("focus_concepts"),
        "technicals": full.get("technicals"),
        "lowbuy_candidates": full.get("lowbuy_candidates"),
        "lowbuy_etfs": full.get("lowbuy_etfs"),
        "stock_techs": full.get("stock_techs"),
        "flow_signals": full.get("flow_signals"),
        "commodity_boards": full.get("commodity_boards"),
        "mainline_rank": full.get("mainline_rank"),
        "long_trend": full.get("long_trend"),
        "team_volume": full.get("team_volume"),
    }
    return json.dumps(keep, ensure_ascii=False, separators=(",", ":"))


def _factcheck_revise(body: str, ctx: dict, cfg: dict, data: str,
                      verdict: str, stock_block: str, timeout: int) -> str:
    """Fact-check the drafted brief against raw data; revise minimally if issues exist.

    Uses a trimmed data slice + hard 500-char output cap: the earlier full-JSON
    prompt hit finish=length twice (12k tokens) and silently skipped fact-checking.
    """
    payload = _factcheck_payload(ctx)
    user = (
        "【核对用数据JSON】\n" + payload +
        "\n\n【候选个股代码池（05/06 只能来自这里）】\n" +
        json.dumps({"mainline_stocks": {k: [s.get("code") for s in v] for k, v in (ctx.get("mainline_stocks") or {}).items()},
                    "lowbuy_stocks": {k: [s.get("code") for s in v] for k, v in (ctx.get("lowbuy_stocks") or {}).items()}},
                   ensure_ascii=False) +
        "\n\n【终审裁决摘要】\n" + str(verdict or "")[:3000] +
        "\n\n【待核对简报正文】\n" + body)
    report = ""
    try:
        report = _chat(cfg, [
            {"role": "system", "content": FACTCHECK_PROMPT},
            {"role": "user", "content": user},
        ], max_tokens=8000, timeout=timeout, model=_role_model(cfg, "judge"), role="事实核对")
    except Exception as exc:  # noqa: BLE001
        print(f"[llm] role 事实核对 failed: {exc} -> retry with 正文 only", flush=True)
        try:
            report = _chat(cfg, [
                {"role": "system", "content": FACTCHECK_PROMPT},
                {"role": "user", "content": ("【核对用数据JSON】\n" + payload +
                                             "\n\n【待核对简报正文】\n" +
                                             "\n\n".join(re.split(r"(?m)^(?=##\s)", body)[-3:]))},
            ], max_tokens=6000, timeout=timeout, model=_role_model(cfg, "judge"), role="事实核对-重试")
        except Exception as exc2:  # noqa: BLE001
            print(f"[llm] role 事实核对 retry failed: {exc2}", flush=True)
            return body
    if not report or "【通过】" in report or "无需修正" in report:
        return body
    if "【必须修正】" not in report and "【建议修正】" not in report:
        return body
    try:
        revised = _chat(cfg, [
            {"role": "system", "content": REVISE_PROMPT},
            {"role": "user", "content": (
                "【核对用数据JSON（修改基准）】\n" + payload +
                "\n\n【事实核对清单】\n" + report +
                "\n\n【待修订简报正文】\n" + body)},
        ], max_tokens=24000, timeout=timeout, model=_role_model(cfg, "writer"), role="修订")
    except Exception as exc:  # noqa: BLE001
        print(f"[llm] role 修订 failed: {exc}", flush=True)
        return body
    m = re.search(r"^#\s+.*$", revised or "", flags=re.M)
    if not m or "## 0" not in revised:
        return body
    return revised.strip()


HEADLINE_PROMPT = """你是A股简报主编。通读了整份简报（02昨日A股与外盘、03重要大事含政策、04事件前瞻、05主线博弈、06低吸布局、07理想持仓、08大宗与资源、09趋势主线）之后，最后才写 01 今日推演。只输出这一节，不要重复其他栏目。原「今日定调」大段结论与推演等价，不要再写整段定调，直接按下面分点写：
## 01 今日推演
**一句话结论**：<≤40字，写"大盘定性 + 核心板块强/弱 + 盯什么"；只用大盘定性与板块名，不要写上证/深证/创业板指点位数字>
**盘面与情绪**（每条一行，用 "- " 开头）：
- <涨停/跌停、最高连板、涨跌家数、晋级率>
- <昨日涨停溢价、红盘率、涨停行业分布>
- <主力净流入前3 / 后3（板块名+亿元）>
- <情绪周期定位 + 一句依据>
- <量能环比 + 一句定性>
**今日推演**（每条一行，用 "- " 开头）：
- 基准情景（约X%）：最可能怎么走 + 触发条件（时间点+数值）
- 乐观情景（约Y%）：什么条件下转强 + 对应方向
- 悲观情景（约Z%）：什么条件下转弱 + 对应方向
- 主线判定：延续/高开兑现/低开修复/高低切——条件……
- 上期跟踪：必须依据【上期复盘核对】的真实次日涨跌写"兑现/未兑现/需修正+原因"；若核对显示无历史预测，才写"首期，无对照"
**操作清单**（每条一行，用 "- " 开头，**一行只写一个板块/一个动作，禁止用"；"把多个板块串成一段**；2~6条）：
- **写成人话、能照着做**：不要用板块指数点位（如"通信设备破7239.56"），散户无法跟踪；改用可执行的简单条件："集合竞价低开>2%即减半"、"开盘15分钟不翻红就减"、"反抽不过20日线（ETF价0.807）减半"、"跌破ETF 20日线0.807减半，止损0.764"、"止损=现价下方3%"。
- **动作必须说清是"哪种减"**：不要只写"减仓"两个字。每条动作写成"触发条件 → 动作"：反抽减仓要写"反抽到什么价位卖多少、不反抽就不卖"；破位止损要写"跌破X无条件清/减半"；开盘处理写"低开>2%先减半、翻红则留"；持有写"不破X继续拿，破X再减"。
  - 反例（不合格）：「半导体设备：减半」——没说什么条件下减、减多少。
  - 正例（合格）：「半导体设备ETF：①反抽0.80不过→卖一半；②跌破0.74→全清；③开盘低开>2%先卖一半」。
- 条目模板：`- 已持有｜半导体设备ETF：反抽不过0.80卖一半，跌破0.74清仓，止损0.764`；`- 已持有｜白酒：不破20日线85.69继续拿，破85.69减半`；`- 未持有｜个护用品：放量站上37.9才可≤1成`；`- 降仓开关：成交跌破1.1万亿或跌停>30家，总仓降到3成`
- 没有仓位的方向不要写；每个已持有板块给一个明确动作（减仓/持有/止损），不要让用户自己从"暂停/观察"里猜。
**全局风险**（每条一行，用 "- " 开头，2~3条全市场级风险，每条带阈值和观察时点）
要求：必须综合全篇（昨日A股与资金、外盘与美股链条、重要大事与政策、事件前瞻、主线、低吸与理想持仓、大宗与资源、趋势主线），不能只复述某一条；与 05/06/07 的判断一致，且**一句话结论里可以点出 09 趋势主线的最强方向**（如"中期看 XX"）；禁止空话，禁止英文指标名；重点词用 **加粗**，不要整句加粗。**操作清单必须从 05/06/07 的决策直接翻译过来：07 失效清单里给减仓/止损的必须在操作清单写清可执行条件与比例，给加仓的写清触发价，不能只写"暂停/观望"；不要出现板块指数点位。**
注意：一句话结论写"大盘情况 + 核心板块"，不要出现 3600 点之类的指数数字；盘面与情绪不要复述指数点位。"""


def _finalize_headline(body: str, ctx: dict, cfg: dict, data: str, timeout: int) -> str:
    """Generate 01 今日定调 AFTER the rest of the brief, then move it to the top.

    The model writes 02~09 first; a dedicated final call reads the completed sections
    and distils the one-line call, 一句话结论 and 盘面与情绪. If the call fails we keep
    the model's own 01.
    """
    text = body.strip()
    m = re.search(r"^#\s+.*$", text, flags=re.M)
    header = m.group(0) if m else ""
    rest = text[m.end():] if m else text
    rest = re.sub(r"(?ms)^##\s*01[^\n]*\n.*?(?=^##\s*\d|\Z)", "", rest).strip()
    if not rest:
        return body
    try:
        retro = sanitize_context(ctx).get("retro") or {}
        retro_txt = json.dumps(retro, ensure_ascii=False, separators=(",", ":"))[:6000] if retro else "无"
        call = _chat(cfg, [
            {"role": "system", "content": HEADLINE_PROMPT},
            {"role": "user", "content": (
                f"【本次时段】{ctx.get('session_cn') or '盘前'}（{ctx.get('session') or 'premarket'}）。"
                + ("01 的「操作清单」必须写成\"下午操作\"，写清下午开盘前该减仓/止损/持有的价位与比例；06 的持仓应对写\"已低吸的人下午怎么办\"。"
                   if (ctx.get('session') == 'midday') else "")
                + "\n\n以下是已写好的简报正文（02~09）和原始关键数据。请回看全部内容，最后提炼 01 今日定调。\n\n"
                "【上期复盘核对（系统用真实行情计算，必须写入 上期跟踪，结论与此一致）】\n" + retro_txt +
                "\n\n【简报正文】\n" + rest + "\n\n【原始数据摘要】\n" + data[:12000])},
        ], max_tokens=6000, timeout=timeout, model=_role_model(cfg, "writer"), role="主编定调").strip()
    except Exception:  # noqa: BLE001
        call = ""
    if not call:
        return body
    call = re.sub(r"^##\s*01[^\n]*\n", "", call).strip()
    call = re.sub(r"^#\s+.*\n?", "", call).strip()
    if call and not call.startswith("##"):
        call = "## 01 今日定调\n" + call
    # Deterministic safety net: if the editor dropped 操作清单, synthesise it from 05/06
    # decisions so a holder is never left with only "暂停/再谈".
    if not re.search(r"(?m)^\**\s*(?:操作清单|今日操作|持仓动作)", call):
        fallback = _build_action_list(rest.split("## 05")[-1] if "## 05" in rest else rest)
        if fallback:
            block = "**操作清单**\n" + "\n".join(f"- {x}" for x in fallback)
            risk_at = call.find("**全局风险**")
            call = (call[:risk_at].rstrip() + "\n" + block + "\n" + call[risk_at:]) if risk_at > 0 else (call.rstrip() + "\n" + block)
    return (header + "\n\n" if header else "") + call + "\n\n" + rest + "\n"


def _build_action_list(tail: str) -> list[str]:
    """Synthesise actionable lines from 05/06 decisions and 07 失效清单."""
    lines: list[str] = []
    # 1) 07 失效清单: board lines saying 减仓/止损 (skip section labels)
    sec07 = tail.split("## 07")[-1] if "## 07" in tail else ""
    for m in re.finditer(r"(?m)^[ \t]*[-*][ \t]*\**([^：:｜|\n]{2,20}?)\**[ \t]*[：:｜|][ \t]*([^\n]+)$", sec07):
        board, rest = _plain_name(m.group(1)), m.group(2)
        if any(k in board for k in ("失效清单", "总仓位", "进攻仓", "防守仓", "理想持仓表", "仓位上限")):
            continue
        if re.search(r"减仓|止损|清仓|卖出", rest):
            lines.append(f"已持有者：**{board} 减仓/止损**（反抽减仓或破位止损：{rest[:40]}）")
    # 2) 05/06 卡片决策
    for m in re.finditer(r"(?m)^###\s*\**([^（(\n*]+?)\**\s*[（(]([^）)\n]*)[）)]", tail or ""):
        board = _plain_name(m.group(1))
        meta = m.group(2)
        if not board:
            continue
        dm = re.search(r"(?:决策|操作)\s*[:：]\s*(加仓|减仓|观望|低吸)", meta)
        if not dm:
            continue
        dec = dm.group(1)
        if dec == "减仓":
            lines.append(f"已持有者：**{board} 反抽减仓/破位止损**（反抽不过压力位卖一半，跌破卡内失效价全清）")
        elif dec == "加仓":
            lines.append(f"未持有者：**{board}** 按卡内触发价分批低吸")
        elif dec == "观望":
            lines.append(f"未持有者：**{board}** 暂不追高，等卡内触发价；已持有者按卡内失效位止损")
    out: list[str] = []
    for x in lines:
        if x not in out:
            out.append(x)
    return out[:4]


def _plain_name(name: str) -> str:
    return re.sub(r"[*\s]", "", str(name or ""))


def template_report(ctx: dict) -> str:
    """Deterministic Markdown when no LLM key is configured."""
    lines = [f"# A股板块简报 · {ctx['date']}（{ctx.get('session_cn') or '盘前'}）", ""]
    if ctx.get("board_date"):
        lines += [f"> 板块数据：{ctx['board_date']} 收盘｜消息：近 24 小时（含隔夜）", ""]
    m = ctx.get("market") or {}
    parts = []
    if m.get("up") is not None:
        parts.append(f"涨 {m['up']} / 跌 {m.get('down')} / 平 {m.get('flat')}")
    if m.get("zt") is not None:
        parts.append(f"涨停 {m.get('zt')} / 跌停 {m.get('dt')}，最高 {m.get('height')} 板")
    if parts:
        lines += ["## 市场宽度", "；".join(parts), ""]

    gm = ctx.get("global_markets") or {}
    if gm.get("futures") or gm.get("indices") or gm.get("bonds"):
        lines.append("## 隔夜外盘（背景）")
        if gm.get("bonds"):
            b = gm["bonds"]
            def fmt(v, chg):
                if v is None:
                    return "缺失"
                return f"{v:.2f}" + ("" if chg is None else f"（{chg:+.1f}bp）")
            lines.append(f"- 美债：10Y {fmt(b.get('us10'), b.get('us10_chg'))}，2Y {fmt(b.get('us2'), b.get('us2_chg'))}，"
                         f"10-2利差 {b.get('us_spread_10_2','—')}；中债10Y {fmt(b.get('cn10'), b.get('cn10_chg'))}（数据日 {b.get('date','—')}）")
        for label, key in (("原油/金属", "futures"), ("美股/恒指", "indices")):
            rows = gm.get(key) or []
            if rows:
                seg = "；".join(f"{r['name']} {r['price']:g}（{r['pct']:+.2f}%）" for r in rows)
                lines.append(f"- {label}：{seg}")
        if gm.get("unavailable"):
            parts = []
            for u in gm["unavailable"]:
                if isinstance(u, dict):
                    parts.append(f"{u.get('name', '')}（{u.get('note', '')}）")
                elif isinstance(u, (list, tuple)) and len(u) >= 2:
                    parts.append(f"{u[0]}（{u[1]}）")
                else:
                    parts.append(str(u))
            lines.append("- 未覆盖：" + "；".join(parts))
        lines.append("")

    if ctx.get("indices"):
        lines += ["## 主要指数", "| 指数 | 收盘 | 涨跌幅 | 成交额(亿) |", "| --- | ---: | ---: | ---: |"]
        for idx in ctx["indices"]:
            amount = idx.get("amount")
            lines.append(f"| {idx['name']} | {idx.get('price')} | {idx.get('pct'):+.2f}% | {(amount or 0)/1e8:.0f} |")
        lines.append("")

    industries = sorted(ctx.get("industries") or [], key=lambda r: -r.get("pct", 0))
    if industries:
        lines += ["## 领涨行业（前8）", "| 行业 | 涨跌幅 | 5日 | 主力今日(亿) | 主力5日(亿) | 领涨股 |",
                  "| --- | ---: | ---: | ---: | ---: | --- |"]
        for r in industries[:8]:
            lines.append(f"| {r['name']} | {r.get('pct', 0):+.2f}% | {r.get('pct5', 0):+.2f}% | {r.get('main', 0):+.1f} | {r.get('main5', 0):+.1f} | {r.get('leader', '')} |")
        lines += ["", "## 领跌行业（前8）", "| 行业 | 涨跌幅 | 5日 | 主力今日(亿) | 主力5日(亿) |",
                  "| --- | ---: | ---: | ---: | ---: |"]
        for r in industries[-8:][::-1]:
            lines.append(f"| {r['name']} | {r.get('pct', 0):+.2f}% | {r.get('pct5', 0):+.2f}% | {r.get('main', 0):+.1f} | {r.get('main5', 0):+.1f} |")
        lines.append("")

    focus = ctx.get("focus_concepts") or []
    if focus:
        lines += ["## 重点概念", "| 概念 | 涨跌幅 | 5日 | 主力今日(亿) | 主力5日(亿) |", "| --- | ---: | ---: | ---: | ---: |"]
        for r in sorted(focus, key=lambda r: -r.get("pct", 0)):
            lines.append(f"| {r['name']} | {r.get('pct', 0):+.2f}% | {r.get('pct5', 0):+.2f}% | {r.get('main', 0):+.1f} | {r.get('main5', 0):+.1f} |")
        lines.append("")

    consumers = ctx.get("consumer_boards") or []
    if consumers:
        lines += ["## 消费/内需板块", "| 板块 | 涨跌幅 | 5日 | 主力今日(亿) | 主力5日(亿) |", "| --- | ---: | ---: | ---: | ---: |"]
        for r in sorted(consumers, key=lambda r: -r.get("pct", 0)):
            lines.append(f"| {r['name']} | {r.get('pct', 0):+.2f}% | {r.get('pct5', 0):+.2f}% | {r.get('main', 0):+.1f} | {r.get('main5', 0):+.1f} |")
        lines.append("")

    tech = ctx.get("technicals") or {}
    if tech:
        lines.append("## 技术面（同花顺板块日K）")
        for name, ind in list(tech.items())[:20]:
            lines.append(
                f"- {name}：收 {ind.get('close')}｜MA20 {ind.get('ma20')}（{'上' if ind.get('above_ma20') else '下'}）"
                f"｜MA60 {ind.get('ma60')}（{'上' if ind.get('above_ma60') else '下'}）"
                f"｜布林%B {ind.get('boll_pct_b')}　带宽 {ind.get('boll_bandwidth')}%"
                f"｜20日回撤 {ind.get('drawdown_20')}%｜量比 {ind.get('volume_ratio')}"
                f"｜支撑 {ind.get('support')} / 压力 {ind.get('pressure')}"
            )
        lines.append("")
    cal = gm.get("calendar") or {}
    if cal.get("today") or cal.get("upcoming"):
        lines.append("## 事件前瞻（今明两日）")
        for label, key in (("今日", "today"), ("待公布", "upcoming")):
            rows = cal.get(key) or []
            for c in rows[:8]:
                lines.append(f"- {c.get('time')} {c.get('region')} {c.get('event')}（重要性{c.get('importance')}，预期{c.get('forecast') or '—'}，前值{c.get('previous') or '—'}）")
        lines.append("")
    gm_leaders = (gm.get("us_leaders") or [])
    if gm_leaders:
        seg = "；".join(f"{u['name']}({u['symbol']}) {u['pct']:+.2f}%" for u in gm_leaders[:10])
        lines.append(f"- 美股头部股：{seg}")
    mls = ctx.get("mainline_stocks") or {}
    if mls:
        lines.append("## 主线个股候选（观察参考）")
        for board, cons in list(mls.items())[:4]:
            seg = "；".join(f"{c.get('code')} {c.get('name')}（{c.get('pct')}%，量比{c.get('volume_ratio')}）" for c in cons[:6])
            lines.append(f"- {board}：{seg}")
        lines.append("")
    lbe = ctx.get("lowbuy_etfs") or {}
    if lbe:
        lines.append("## 低吸ETF锚定（价格可跟踪）")
        for board, e in list(lbe.items())[:8]:
            lines.append(f"- {board}：{e.get('code')} {e.get('name')} 现价 {e.get('close')}｜20日线 {e.get('ma20')}｜20日高 {e.get('high20')} / 低 {e.get('low20')}｜量比 {e.get('vol_ratio')}")
        lines.append("")
    lbt = ctx.get("lowbuy_stocks") or {}
    if lbt:
        lines.append("## 低吸观察个股（仅观察，不构成买卖建议）")
        for board, cons in list(lbt.items())[:6]:
            seg = "；".join(f"{c.get('code')} {c.get('name')}（{c.get('pct')}%，量比{c.get('volume_ratio')}）" for c in cons[:5])
            lines.append(f"- {board}：{seg}")
        lines.append("")
    flow = ctx.get("flow_signals") or {}
    if flow:
        lines.append("## 资金流向信号")
        label = {"sustained_in": "持续净流入", "probe": "单日试探", "distribute": "高位兑现", "crowded": "价涨钱走"}
        for key, cn in label.items():
            rows = flow.get(key) or []
            if rows:
                seg = "；".join(f"{r.get('name')}（今日{r.get('main')}亿/5日{r.get('main5')}亿/20日{r.get('main20')}亿）" for r in rows[:5])
                lines.append(f"- {cn}：{seg}")
        lines.append("")

    news = (ctx.get("news") or [])
    if news:
        lines.append("## 消息面（按主题归类，近期快讯）")
        by_topic: dict[str, list[dict]] = {}
        for item in news:
            for topic in item.get("topics") or []:
                by_topic.setdefault(topic, []).append(item)
        for topic in sorted(by_topic, key=lambda t: -len(by_topic[t])):
            lines.append(f"### {topic}")
            for item in by_topic[topic][:3]:
                lines.append(f"- {item.get('time', '')} [{item.get('source', '')}] {item.get('text', '')[:110]}")
        lines.append("")
    lines += ["*自动生成，仅供研究，不构成买卖建议。*"]
    return "\n".join(lines)


def limit_bold(text: str, max_bold: int = 5) -> str:
    """Keep only the first N bold segments so 'bold = key conclusion' stays meaningful."""
    count = 0

    def repl(match: re.Match) -> str:
        nonlocal count
        count += 1
        return match.group(0) if count <= max_bold else match.group(1)

    text = re.sub(r"\*\*(.+?)\*\*", repl, text)
    return re.sub(r"^\*\s*\*\*(\S[^*]*)\*\*\s*$", r"\1", text, flags=re.M)


def strip_markdown(text: str) -> str:
    """Remove the few Markdown markers the model may add, for email-safe plain text."""
    text = re.sub(r"^#{1,6}\s*", "", text, flags=re.M)
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"`(.+?)`", r"\1", text)
    return text
