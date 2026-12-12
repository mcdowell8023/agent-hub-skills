#!/usr/bin/env python3
"""rift-dispatch 跨文件一致性校验（**数据层**）—— 每次改路由规则后跑一遍。

🔴 **覆盖面如实说明**：本脚本比对的是 `SKILL.md` 与 `model-catalog.json` 的**结构化数据**
（豁免集 / 白名单 / 钱包顺序与 modelId / providers map / pi 侧配置）。
⚠️ `model-routing.md` 主要用来**搜旧语残留**；🔴 唯一的结构比对是 §3n（§0 派发链 ⇔ LADDER/T0，
2026-09-24 加）—— 其余表格⛔仍不比对，别把「三处一致」理解成三份都做了结构比对。

🔴 **§2 伪代码的行为正确性⛔不在本脚本** —— 那由 `scripts/pipeline-test.py` 负责：
   它直接【执行】markdown 里的伪代码并跑 17 条用例断言落点。两个都要跑。


⚠️ 三条自身教训（都踩过）：
1. 正则字符类记得带 `_`（`qmodel_38max` 的下划线漏了导致 3 条误报）
2. 断言查【性质】⛔ 别查实现字符串（查 `'args.model or args.provider' in S`，一重构就假失败）
3. ⛔ 别硬编码 `~/.claude/skills/...` —— 那是软链副本，换台机器 clone 就验错对象
"""
import ast, json, re, sys, pathlib

B = pathlib.Path(__file__).resolve().parent.parent      # 🔴 相对自身定位，⛔ 不硬编码
d = json.load(open(B/'history/pre-personal-plans/model-catalog.json'))
S = (B/'history/pre-personal-plans/ROUTING-REFERENCE.md').read_text()
R = (B/'history/pre-personal-plans/model-routing.md').read_text()
PI = pathlib.Path.home()/'.pi/agent/models.json'
pi = json.load(open(PI)) if PI.exists() else None

# 🔴 T0 免费池字面量（2026-09-29）：直接执行 SKILL 里那一段赋值取值 —— ⛔ 不用正则拆字段
#    （条目里有 set()、None、嵌套 ⇒ 正则一定会漏；只给 `set` 一个内建，别的名字一概不给）
_FP = re.search(r"^FREE_POOL = \[\n.*?^\]", S, re.S | re.M)
_ns = {}
if _FP: exec(_FP.group(0), {'__builtins__': {'set': set}}, _ns)
SK_FP = sorted(_ns.get('FREE_POOL', []), key=lambda x: x['priority'])

e = []
def chk(cond, msg):
    if not cond: e.append(msg)
w = []                                   # ⚠️ 只提醒、⛔ 不致失败（如免费条目截止已过：该清理了，但不是规则错）
def warn(cond, msg):
    if not cond: w.append(msg)

# ── 1. 豁免集：SKILL 与 catalog 一致，且 pi / jdcloud / deepseek 都不在里面 ──
sk  = set(re.findall(r"'([a-z0-9._\-]+)'",
      re.search(r"EXEMPT_PROVIDERS\s*=\s*\[(.*?)\]", S, re.S).group(1)))
cat = set(k for k in d['whitelist']['exempt'] if not k.startswith('_'))
chk(sk == cat, f"豁免集 SKILL≠catalog: {sorted(sk ^ cat)}")
for bad in ('pi', 'jdcloud-joyagent', 'deepseek'):
    chk(bad not in sk,  f"⛔ {bad} 不该在 SKILL EXEMPT")
    chk(bad not in cat, f"⛔ {bad} 不该在 catalog exempt")

# ── 2. 白名单：SKILL 与 catalog 一致 ──
# ⚠️ 遍历 catalog 里实际存在的 provider 键，⛔ 别硬编码名字——
#    provider 会被停用（京东 2026-09-09），硬编码会让脚本自己 KeyError 崩掉
NON_PROVIDER = {'consequences'}          # ⚠️ whitelist 下的 list 不都是 provider
WL_PROVIDERS = [k for k, v in d['whitelist'].items()
                if not k.startswith('_') and isinstance(v, list) and k not in NON_PROVIDER]
chk(WL_PROVIDERS, "catalog whitelist 里一个 provider 都没有")
for prov in WL_PROVIDERS:
    wl_ids = set(d['whitelist'][prov])
    m = re.search(rf"'{re.escape(prov)}':\s*\[(.*?)\]", S, re.S)
    chk(m is not None, f"SKILL 缺 {prov} 白名单")
    if m:
        # ⚠️ 字符类必须带 `/` —— 2026-09-29 起有 `stealth/space-bunny-alpha` 这种带斜杠的 id
        chk(wl_ids == set(re.findall(r"'([A-Za-z0-9._/\-]+)'", m.group(1))),
            f"{prov} 白名单 SKILL≠catalog")

# ── 3. 钱包：SKILL 与 catalog 全序 + modelId 一致 + JD 必须大写 modelId ──
wp = d['walletPriority']['modelProviderPreference']
wpref = re.search(r"WALLET_PREF = \{(.*?)\n\}", S, re.S).group(1)
for m, v in wp.items():
    # ⚠️ 必须带冒号切 —— 键和元组里的 modelId 字面相同（'deepseek-v4-pro' 出现两次），
    #    不带冒号会切在 modelId 上，只截到第一个元组。本轮踩过（第三次栽在正则太朴素）。
    seg = wpref.split(f"'{m}':")
    chk(len(seg) > 1, f"SKILL WALLET_PREF 缺 {m}")
    if len(seg) > 1:
        # ⚠️ 比【全序 + 每个 provider 的真实 modelId】，⛔ 不只比 first
        #    （只比 first 会漏掉「首选没变、次选或 modelId 错」）
        block = seg[1].split('],')[0]
        pairs = re.findall(r"\('([a-z0-9._\-]+)',\s*'([A-Za-z0-9._\-]+)'\)", block)
        got_order = [u for u, _ in pairs]
        # ⚠️ 2026-09-09 结构改了：三池【轮换】⇒ 用 rotation 列表，⛔ 不再是 first/then
        want_order = list(v.get('rotation') or ([v['first']] + list(v.get('then', []))))
        chk(got_order == want_order,
            f"{m} provider 顺序 SKILL={got_order} catalog={want_order}")
        for u, mid in pairs:
            expect = d['models'].get(m, {}).get('providers', {}).get(u, {})
            if isinstance(expect, dict) and expect.get('modelId'):
                chk(mid == expect['modelId'],
                    f"{m}@{u} modelId SKILL={mid} catalog={expect['modelId']}")
# ⚠️ 原有「JD modelId 必须大写」断言随京东 2026-09-09 停用一并移除。
#    恢复京东时要连同这条断言一起加回（归档文件的恢复清单里有记）。
chk(wp['deepseek-v4-flash'].get('noJdcloud') is True, "flash 必须标 noJdcloud")

# ── 3b. 折扣窗口：catalog 与 SKILL 的 DISCOUNT_WINDOWS 必须对得上 ──
dw = d['walletPriority'].get('discountWindows')
chk(dw is not None, "catalog 缺 discountWindows")
if dw:
    cat_pools = {k for k in dw if not k.startswith('_') and k not in ('overlap', 'caveat')}
    sk_block = re.search(r"DISCOUNT_WINDOWS = \{(.*?)\n\}", S, re.S)
    chk(sk_block is not None, "SKILL 缺 DISCOUNT_WINDOWS")
    if sk_block:
        sk_pools = set(re.findall(r"^\s{2}'([a-z0-9\-]+)':", sk_block.group(1), re.M))
        chk(sk_pools == cat_pools, f"折扣池 SKILL={sorted(sk_pools)} catalog={sorted(cat_pools)}")
        for pool in cat_pools & sk_pools:
            want = set(dw[pool].get('models', []))
            seg = sk_block.group(1).split(f"'{pool}':")[1]
            got = set(re.findall(r"'([a-z0-9.\-]+)'", seg.split('}')[0]))
            got -= {'models', 'when'}
            chk(want <= got, f"{pool} 折扣模型 catalog={sorted(want)} SKILL 未全覆盖={sorted(want-got)}")
    chk('is_discounted_now' in S, "SKILL 缺 is_discounted_now()")
    # 🔴 折扣判断⛔不得出现在【选档位】那一段（2026-08-12 跨档下调的病根）
    sel = re.search(r"# ═══ 4\. 选模型.*?# ═══ 5\.", S, re.S)
    chk(sel is None or 'is_discounted_now' not in sel.group(0),
        "⛔ 折扣判断混进了【选档位】段落——2026-08-12 的 bug 正是这样跨档下调的。"
        "价格只许在【档位内选落点】那一步介入")
chk('jdcloud' not in re.search(r"'deepseek-v4-flash':.*?\],", S, re.S).group(0),
    "WALLET_PREF flash 不该含京东")

# ── 3c. 🔴 TIER_PEERS：SKILL ↔ catalog 一致，且每个 peer 必须带实测依据 ──
#    ⚠️ 0909 审查指出：靠注释约束「同档」防不住后来误加跨档 peer ⇒ 这里做成机器可校验。
m = re.search(r"TIER_PEERS\s*=\s*\{(.*?)\n\}", S, re.S)
chk(m is not None, "SKILL 里找不到 TIER_PEERS")
if m:
    sk_peers = {}
    for km in re.finditer(r"'([a-z0-9.\-]+)':\s*\[(.*?)\]", m.group(1), re.S):
        sk_peers[km.group(1)] = re.findall(r"\('([^']+)',\s*'([^']+)'\)", km.group(2))
    cat_tp = d.get('walletPriority', {}).get('tierPeers', {})
    # ⚠️ ⛔ 别按 `_` 前缀过滤说明键 —— **emoji 开头的键漏得掉**（0909 在 versionlessAliases 上
    #    踩过一次，0910 又在 tierPeers 的 `🔴 emptied_20260910` 上踩了第二次）。
    #    ⇒ 判据用**值的形状**：必须是 dict 且含 'peers'。
    cat_peers = {k: [(p['upstream'], p['modelId']) for p in v['peers']]
                 for k, v in cat_tp.items() if isinstance(v, dict) and 'peers' in v}
    chk(sk_peers == cat_peers, f"TIER_PEERS SKILL≠catalog: SKILL={sk_peers} catalog={cat_peers}")
    # ⚠️ 费率列允许 `None`（0910：T3 的 qwen3.8-max 倍率未测，⛔ 不许填数字凑齐）
    #    ⛔ 只写 [\d.]+ 会让该档**整个漏出 ladder 集合**，下面那条断言就空转了。
    ladder = set(re.findall(r"\('([a-z0-9.\-]+)',\s*(?:[\d.]+|None)\)",
                 re.search(r"(?<![A-Z_])LADDER\s*=\s*\[(.*?)\]", S, re.S).group(1)))
    for base, peers in sk_peers.items():
        chk(base in ladder, f"TIER_PEERS 的键 {base} ⛔ 不是阶梯模型")
        ent = cat_tp.get(base, {})
        chk(bool(ent.get('evidence')), f"⛔ {base} 的 tierPeers 缺 evidence —— 同档结论必须有实测依据")
        for up, mid in peers:
            # 🔴 peer ⛔ 不得是【另一个阶梯档位】的模型 —— 那是跨档，不是档内换落点
            chk(mid not in ladder,
                f"⛔ {base} 的 peer {mid} 本身就是阶梯模型 ⇒ 跨档，TIER_PEERS 只许档内换落点")
            # ⚠️ 0909 二审抓到：只允许豁免集会【误伤】白名单 provider 上的合法 peer。
            #    validate() 实际放行两条路径：upstream ∈ EXEMPT，或 upstream ∈ WHITELIST 且 model 在其清单内。
            #    ⛔ 补缺口时别把合法路径一起堵死（见 feedback-plugging-a-gap-blocks-valid-paths）。
            wl_ok = up in WL_PROVIDERS and mid in set(d['whitelist'][up])
            chk(up in cat or wl_ok,
                f"⛔ peer {up}/{mid} 既不在豁免集、也不在白名单清单内 ⇒ validate() 会拦掉它")

# ── 3d. 🔴 反残留：新设计上线后，⛔ 旧的相反陈述不得留在【当前规则三份】里 ──
#    ⚠️ 0909 四轮异构审查抓了 13 条同一形状的问题：改了权威定义，但速查/用例表/降级链没跟着改。
#    脚本只比结构化数据 ⇒ 散文漂移必须**单独钉**。⛔ CHANGELOG 是历史，不在检查范围。
C_RAW = (B/'history/pre-personal-plans/model-catalog.json').read_text()
CUR = {'SKILL.md': S, 'model-routing.md': R, 'model-catalog.json': C_RAW}
#    ⚠️ 0909 第 5 轮审查抓到：只扫两份会漏掉 catalog 里的同类残留 ——
#       **补缺口时把范围也补全**，⛔ 别留第三份没扫。
HISTORICAL = re.compile(r'历史存档|已作废|已被 v|旧记|correction|计数已过期|历史快照|formerPreferred')
# ⚠️ needle 必须**同时**命中「主题」和「在断言路由角色」两个条件 ——
#    第一版只搜「官方 API」，把【价格对比】小节也报成残留（6 报里 2 个是误报）。
#    ⛔ 守卫误报多了就会被忽略（同 feedback-plugging-a-gap-blocks-valid-paths）。
ROLE = re.compile(r'兜底|降级链|fallback|顺位|拿不到才|最后一档|永远只做')
# ⚠️ **描述历史 bug 的句子⛔不是在立规则** —— 第一版没区分，17 报里 7 个是这类误报。
#    判据：句子里出现 is_night / 「那个 bug」/「旧写法」= 在讲过去，⛔ 不在规定现在。
DESCRIPTIVE = re.compile(r'is_night|那个 bug|旧写法|越过档位边界|换成【低档】|换成了低档|留下的空档'
                        # ⚠️ **否定语境**也不是在立规则：「⛔ 不参与『做砸就升档』那条路径」
                        #    是在说 LAST_RESORT【不走】质量路径 —— 它本身就已经限定清楚了。
                        r'|不参与|⛔ ?不走|不受此约束|不是阶梯的|⛔ ?不是 ?T5')
# 🔴 由 SKILL 实际执行的 LADDER + TIER_PEERS 推出「哪些档有同档替代」，供下面的反残留守卫用
_LADDER_IDS = re.findall(r"\('([a-z0-9._\-]+)',", re.search(r"(?<![A-Z_])LADDER\s*=\s*\[(.*?)\]", S, re.S).group(1))
_PEER_TIERS = sorted(f'T{_LADDER_IDS.index(k) + 1}' for k in (sk_peers if m else {}) if k in _LADDER_IDS)
_PEER_QUALIFIERS = tuple(f'仅 {t}' for t in _PEER_TIERS) or ('（无同档替代）',)
RESIDUE = [
  # (主题正则, 必须【同时出现】的限定语, 说明)
  # ⚠️ 第 7 轮又漏了一批同义写法（做砸才用 / 做砸后接手 / 做砸就升 / 做砸过一轮时进入…）。
  #    ⇒ ⛔ 别再逐条枚举，改成【做砸 + 动作词】的窗口匹配。
  (re.compile(r'唯一入口|才升 ?K3|做砸[^。\n]{0,12}(才|就|后)[^。\n]{0,6}(升|用|接手|进入|起步)'), ('质量/成本',),
   '「升档需做砸」⛔ 必须限定为【质量/成本升档】——可用性换档不受此约束'),
  (re.compile(r'模型固定|固定 ?`?github-copilot/gpt-5\.5|不受 P0 约束'), ('默认', '旧说法'),
   'review 的模型是**默认值**⛔不是「固定/不可覆盖」；选出的组合照样过 validate()，⛔ 不是「不受 P0 约束」'),
  # ⭐ 2026-10-06：审查默认迁 codex（copilot 全族已死）。反残留：现行规则区⛔不许再写
  #    「审查默认 github-copilot/gpt-5.5」这类旧口径 —— 要讲历史就带上 📜 / 迁移前 / 旧通道。
  (re.compile(r'默认[^。\n]{0,20}github-copilot/gpt-5\.5'
              r'|审查默认[^。\n]{0,10}gpt-5\.5'
              r'|github-copilot/gpt-5\.5[^。\n]{0,10}审查默认'), ('📜', '历史', '2026-10-06 前', '旧通道', '迁移前'),
   '审查默认 2026-10-06 起是 codex（CLI）—— copilot 全族已屏蔽（凭据已删），别再写它是默认；要讲历史就带上「📜 / 迁移前」', 'strict'),
  # 🔴 限定语**由 SKILL 的 TIER_PEERS 推出**，⛔ 不写死 —— 09-29 实测：写死的「仅 T3」在 T3 清空、T1 有 peer 之后
  #    反过来拦截正确写法（守卫把当时的事实编成了常量，事实一变守卫就站到错的一边）。
  (re.compile(r'四池 ?\+ ?同档替代|四池轮换 ?\+'), _PEER_QUALIFIERS,
   f'⛔ 别把「四池 + 同档替代」当通则：同档替代目前只在 {"/".join(_PEER_TIERS) or "（无）"}（由 SKILL 的 TIER_PEERS 推出）'),
  # ⭐ 2026-09-29 T0 改成登记表：「T0 只有 hy3 / 唯一成员」是 09-15~09-28 的事实，现在只许以历史口吻出现
  (re.compile(r'T0[^。\n]{0,6}(唯一成员|只(有|剩|留)[^。\n]{0,4}hy3)'), ('📜', '当时', '09-15 ~ 09-28'),
   'T0 已是 FREE_POOL 登记表（三条），⛔ 别再写「T0 只有 hy3」—— 要讲历史就带上时间'),
  (re.compile(r'官方 ?API|deepseek/\*'), ('手动', '已不是自动兜底', '不在自动降级链'),
   '`deepseek/*` ⛔ 已不是自动兜底，⛔ 不许再写「永远兜底/前面拿不到才用」'),
  # ⭐ 2026-10-02：并发两类的付费起步档自 09-10 起是 T1（SKILL ENTRY，§3p 已对 catalog entryTier / routing §6 两张表做结构性比对）。
  #    §3p 够不着自由文本 —— r4 审查在 catalog 的 4 个说明字段里翻出「并发仍从 T2 起步」（entryTier._note、codebuddyDefaultModelNote、
  #    glm / v4-flash 的 dispatchNote）。⇒ 反残留：只认「仍写 / 仍从 / 直接从 T2」「N 类 … 起步 / 跳过」这类**陈述现行规则**的措辞；
  #    ⚠️ 限定语只收明确的过去时标记（📜 / 原先 / 曾写），⛔ 不收「09-10 起」—— 那类说明里恰恰常带日期（我自己写的那条陈旧 _note 就带着）。
  (re.compile(r'(concurrency|并发)[^\n|]{0,60}(仍写|仍从|仍是|还是|直接从)[^\n|]{0,12}T2'
              r'|concurrency[^\n|]{0,40}(三类|四类)[^\n|]{0,40}(起步|跳过)'), ('📜', '原先', '曾写'),
   '并发两类的付费起步档自 09-10 起是 T1（SKILL ENTRY）；⛔ 别再写「仍从 / 直接从 T2 起步」，要讲历史就带上「📜 / 原先」', 'strict'),
  # ⭐ 同一批：T1 主落点 09-10 起是 deepseek-v4.1-flash，glm-5.3-flash 只是同档替代 / cb 上的 T1 落点
  #    ⚠️ r5 审查：第一版要求 `T1`…`glm-5.3-flash`…`起` 三个词夹在一起，catalog 里「architecture 从 glm-5.3-flash(0.06x) 起」
  #       「architecture 类的付费起步档已改为 glm-5.3-flash」两种句式都放过去了 ⇒ 放宽成「architecture 附近的 glm-5.3-flash + 起/起步/起点」
  (re.compile(r'architecture[^\n|]{0,60}glm-5\.3-flash[^\n|]{0,16}(起|起步|起点)'
              r'|architecture[^\n|]{0,40}(付费起步档|起步档)[^\n|]{0,16}glm-5\.3-flash'),
   ('cb 上', '同档', '📜', '原先', '曾', '更正'),
   'architecture 的 T1 起步是 deepseek-v4.1-flash（cb 上才是同档 glm-5.3-flash），⛔ 别再写「从 glm-5.3-flash 起」；要讲历史就带「📜 / 更正」', 'strict'),
  # ⭐ 2026-09-29 审查 r3：entryTier.skipFreeEntries 已改成 FREE_POOL.avoidTaskTypes 的只读镜像，
  #    ⛔ 不再是独立数据源 —— 「entryTier 是唯一真源」这句若不带限定，会让人以为改这里就能改免费池排除规则
  (re.compile(r'entryTier[^\n]{0,40}唯一真源|唯一真源[^\n]{0,40}entryTier'), ('分字段', '镜像', 'FREE_POOL'),
   'entryTier 的 paidEntry 仍是权威，但 skipFreeEntries 只是 FREE_POOL avoidTaskTypes 的镜像，⛔ 不要笼统写「唯一真源」'),
]
for _entry_ in RESIDUE:
    topic, musts, why = _entry_[:3]
    strict = len(_entry_) > 3 and _entry_[3] == 'strict'      # strict ⇒ 不吃 DESCRIPTIVE 整行豁免（r5 审查：陈旧说法恰好带「不受此约束」就整行溜走）
    musts = (musts,) if isinstance(musts, str) else musts
    for fn, txt in CUR.items():
        lines = txt.splitlines()
        for ln, line in enumerate(lines, 1):
            if not topic.search(line): continue
            if any(q in line for q in musts): continue
            if HISTORICAL.search(line): continue        # ⛔ 历史存档不算当前规则
            if not strict and DESCRIPTIVE.search(line): continue       # ⛔ 描述旧 bug ≠ 立规则
            if topic.pattern.startswith('官方') and not ROLE.search(line): continue   # ⛔ 价格对比不算
            # ⚠️ **JSON ⛔ 不给「相邻行补限定」的宽限** —— 每行是一个自洽字段，
            #    而 JSON 里字段挨得极密，旁边随便一行带上限定语就会把真残留放过去
            #    （0909 实测：把 dispatchNote 改成无限定写法，守卫竟然全绿）。
            #    markdown 才需要这个宽限（散文会折行）。
            scope = line if fn.endswith('.json') else '\n'.join(lines[ln-1:ln+2])
            chk(any(q in scope for q in musts),
                f"{fn}:{ln} 出现「{topic.pattern}」且在断言路由角色，但缺限定「{'/'.join(musts)}」—— {why}")

# ── 3e. 🔴 测评结果必须【按 model id 查得到数值】，⛔ 不能只躺在散文/轮次记录里 ──
#    ⚠️ 0909 漏过三处：qwen 那轮的分只在 tierPeers.evidence 的**字符串**里；5 个 Copilot 型号
#       连 models 条目都没有；h2h/jdVsVolc 用的是**臂标签**（v4flash / jd）⛔ 不是 model id。
#       ⇒ agent 扫 per-model 字段时**一个都看不到**。（同 feedback-change-the-data-not-the-prose-rule）
#    ⚠️ 六轮记录有**五种结构** ⇒ ⛔ 别假设只有一种，写 normalizer。
ALL_MODELS = dict(d.get('models', {})); ALL_MODELS.update(d.get('claudeModels', {}))

def round_totals(r):
    """六种结构归一成 {model_id: total}；⛔ 认不出就返回 {} 而不是猜。"""
    if not isinstance(r, dict): return {}
    a2m = r.get('_armToModel', {})
    def mid(k): return a2m.get(k, k)
    if isinstance(r.get('scores_120'), dict):
        return {mid(k): v for k, v in r['scores_120'].items() if isinstance(v, (int, float))}
    if isinstance(r.get('totals_120'), dict):
        return {mid(k): v for k, v in r['totals_120'].items() if isinstance(v, (int, float))}
    sc = r.get('scores')
    if isinstance(sc, dict) and all(isinstance(v, dict) and 'total' in v for v in sc.values()):
        return {mid(k): v['total'] for k, v in sc.items()}
    return {}

rounds = [k for k in d if isinstance(d[k], dict) and round_totals(d[k])]
chk(rounds, "catalog 里没有任何可解析的测评轮次记录")
for rk in rounds:
    for m_id, total in round_totals(d[rk]).items():
        ent = ALL_MODELS.get(m_id, {})   # ⚠️ ⛔ 别用 `e` —— 模块级 e 是错误列表（撞过）
        chk(bool(ent), f"⛔ {rk} 给 `{m_id}` 打了分，但 models/claudeModels 里没有这个条目")
        if not ent: continue
        byr = ent.get('blindEvalByRound', {})
        totals = {v.get('total') for v in byr.values() if isinstance(v, dict)}
        totals.add(ent.get('blindEval', {}).get('total'))
        chk(total in totals,
            f"⛔ `{m_id}` 在 {rk} 的分 {total} 在 per-model 数值字段里查不到"
            f"（现有 {sorted(x for x in totals if x is not None)}）—— 分不能只躺在轮次记录里")

# ── 3f. 🔴 子会话标题缩写表：每个可派发落点都必须能拼出标题（用户 2026-09-10 要求）──
#    ⚠️ 标题是派发时才拼的，脚本查不到运行时标题 ⇒ 能查的是【缩写表有没有缺口】。
#       缺一个缩写，派发时就只能瞎编或漏标，规范当场失效。
ATC = d.get('agentTitleConvention', {})
chAbbr, mdAbbr = ATC.get('channelAbbr', {}), ATC.get('modelAbbr', {})
chk(bool(ATC), "catalog 缺 agentTitleConvention")

# ① 所有可派发 model 都要有缩写
dispatchable = set()
for _m, pool in re.findall(r"'([a-z0-9.\-]+)':\s*\[(.*?)\]",
                           re.search(r"WALLET_PREF\s*=\s*\{(.*?)\n\}", S, re.S).group(1), re.S):
    dispatchable |= {mid for _u, mid in re.findall(r"\('([^']+)',\s*'([^']+)'\)", pool)}
dispatchable |= set(re.findall(r"\('([a-z0-9.\-]+)',\s*[\d.]+\)",
                    re.search(r"(?<![A-Z_])LADDER\s*=\s*\[(.*?)\]", S, re.S).group(1), re.S))
dispatchable |= {mid for _u, mid in re.findall(r"\('([^']+)',\s*'([^']+)'\)",
                 re.search(r"TIER_PEERS\s*=\s*\{(.*?)\n\}", S, re.S).group(1))}
for prov in WL_PROVIDERS: dispatchable |= set(d['whitelist'][prov])
dispatchable |= {x['model'] for x in SK_FP}      # ⭐ T0 免费池（09-29）
lr = re.search(r"LAST_RESORT = \('([^']+)', '([^']+)'", S)
if lr: dispatchable.add(lr.group(2))
# ⭐ review 默认落点（2026-10-06 起 codex）—— SKILL ⇔ catalog 结构性比对 + 标题缩写覆盖
_rc_sk = re.search(r"REVIEW_DEFAULT_PROVIDER\s*=\s*'([a-z0-9._\-]+)'", S)
chk(_rc_sk is not None, "SKILL 里找不到 REVIEW_DEFAULT_PROVIDER（review 默认 provider）")
_rv = d.get('dispatchDefaults', {}).get('reviewChannel', {})
chk(bool(_rv), "catalog 缺 dispatchDefaults.reviewChannel（审查默认落点）")
if _rc_sk and _rv:
    chk(_rc_sk.group(1) == _rv.get('provider') == 'codex',
        f"review 默认 provider SKILL={_rc_sk.group(1)!r} catalog={_rv.get('provider')!r}，2026-10-06 起都应是 'codex'")
    chk(_rv.get('channel') == 'cli', "reviewChannel.channel 应为 'cli'（审查全走 CLI）")
    # 降级阶梯：SKILL 字面量 ⇔ catalog fallbackLadder（顺序 + 落点 + ⛔ 不许混入 claude/copilot 族）
    _lad_sk = re.findall(r"\('([a-z0-9._\-]+)',\s*'([A-Za-z0-9._\-/]+)'\)",
                         re.search(r"REVIEW_FALLBACK_LADDER\s*=\s*\[(.*?)\]", S, re.S).group(1))
    _lad_cat = [(x.get('upstream'), x.get('model')) for x in _rv.get('fallbackLadder', [])]
    chk(_lad_sk == _lad_cat,
        f"review 降级阶梯 SKILL={_lad_sk} ≠ catalog={_lad_cat}")
    chk(bool(_lad_sk), "review 降级阶梯为空 —— codex 撞额度后没有出路")
    for u, m in _lad_sk:
        chk(u != 'github-copilot' and not u.startswith('claude'),
            f"⛔ 降级阶梯混入禁族 {u}/{m}（⛔ copilot 已死、⛔ claude 是主会话）")
        chk((u in WL_PROVIDERS and m in set(d['whitelist'][u])) or u in sk,
            f"⛔ 降级阶梯 {u}/{m} 过不了 validate()（白名单/豁免都不认）")
    _sig = str(_rv.get('exhaustedSignatures', ''))
    _rx = re.search(r"CODEX_EXHAUSTED_RX\s*=\s*r'([^']*)'", S)
    chk(_rx is not None, "SKILL 里找不到 CODEX_EXHAUSTED_RX（codex 额度耗尽签名）")
    if _rx:
        for tok in _rx.group(1).split('|'):
            chk(tok.lower() in _sig.lower(),
                f"⛔ CODEX_EXHAUSTED_RX 的签名 {tok!r} 在 catalog reviewChannel.exhaustedSignatures 里没有对应")
# 标题缩写：审查默认模型也要能拼标题（原 gpt-5.5 那条随迁移换掉）
dispatchable.add('gpt-5.5')                       # 📜 旧 review 默认（仍在 catalog 数值字段里被引用）
if _rv.get('defaultModelId'):
    dispatchable.add(_rv['defaultModelId'])       # ⭐ 现审查默认（codex config 实测快照）
missing = sorted(m for m in dispatchable if m not in mdAbbr)
chk(not missing, f"⛔ 这些可派发模型没有标题缩写，派发时拼不出标题: {missing}")

# ② 缩写必须带版本号（⛔ 不许 dsp / glm 这种）—— 用户点名的核心要求
nover = sorted(m for m, a in mdAbbr.items() if not re.search(r'\d', a))
chk(not nover, f"⛔ 缩写必须含版本号，这些没有: {[(m, mdAbbr[m]) for m in nover]}")
# ②b 🔴 无版本别名（-latest）⛔ 不许出现在缩写表里 —— 它按定义带不出版本，
#      给它缩写等于给了一条「可以派无版本落点」的口子。必须先解析成具体型号。
alias = sorted(m for m in mdAbbr if m.endswith('-latest') or m == 'latest')
chk(not alias, f"⛔ 无版本别名不该有缩写（应先解析成具体型号再派）: {alias}")

# ③ 渠道缩写覆盖豁免集 + 白名单
for prov in sorted(set(cat) | set(WL_PROVIDERS)):
    if prov.startswith('_'): continue
    chk(prov in chAbbr, f"⛔ provider `{prov}` 没有渠道缩写，标题拼不出前缀")

# ④ 🔴 同一渠道内⛔不许两个模型撞同一个缩写 —— 否则两个 agent 标题一模一样，分不出来
wp_pairs = []
for m, pool in re.findall(r"'([a-z0-9.\-]+)':\s*\[(.*?)\]",
                          re.search(r"WALLET_PREF\s*=\s*\{(.*?)\n\}", S, re.S).group(1), re.S):
    wp_pairs += re.findall(r"\('([^']+)',\s*'([^']+)'\)", pool)
wp_pairs += [(x['upstream'], x['model']) for x in SK_FP]   # ⭐ 免费落点同样拼标题
byCh = {}
for up, mid in wp_pairs:
    byCh.setdefault(up, {}).setdefault(mdAbbr.get(mid, '?'), set()).add(mid)
for up, m in byCh.items():
    for abbr, mids in m.items():
        chk(len(mids) == 1,
            f"⛔ 渠道 {up} 上 {sorted(mids)} 撞同一缩写 `{abbr}` ⇒ 标题重名。"
            f"按 agentTitleConvention 的例外规则追加 @快照")

# 🔴 屏蔽名单：SKILL 的 BLOCKED_MODELS 必须与 catalog.whitelist.blockedModels 逐条一致
m = re.search(r"BLOCKED_MODELS\s*=\s*\{(.*?)\n\}", S, re.S)
chk(m is not None, "SKILL 里找不到 BLOCKED_MODELS")
if m:
    sk_blk = {km.group(1): set(re.findall(r"'([A-Za-z0-9._\-]+)'", km.group(2)))
              for km in re.finditer(r"'([a-z0-9.\-]+)':\s*\{(.*?)\}", m.group(1), re.S)}
    # ⚠️ ⛔ 别按 `_` 前缀过滤非 provider 键 —— 说明键可能以 emoji 开头（我刚踩到：
    #    `🔴 versionlessAliases` 是 str，被当成 list(str) 拆成了一堆单字）。
    #    ⇒ 判据用**值的类型**：只有 list 才是 provider 清单。
    cat_blk = {k: set(v) for k, v in d['whitelist'].get('blockedModels', {}).items()
               if isinstance(v, list)}
    chk(sk_blk == cat_blk,
        f"屏蔽名单 SKILL≠catalog: 仅SKILL={ {k: sorted(sk_blk.get(k,set())-cat_blk.get(k,set())) for k in sk_blk} } "
        f"仅catalog={ {k: sorted(cat_blk.get(k,set())-sk_blk.get(k,set())) for k in cat_blk} }")
    # 🔴 §3l 带快照后缀的 id（`X-NNNN`）⛔ 不得被当成基名模型 `X` 的同一物
    #    2026-09-11 实测：百炼上 `deepseek-v4-pro` 与 `-0813` 同一句输入 token 数 8 vs 87、
    #    `deepseek-v4-flash` 直接 403（账号无权限）而 `-0731` 200 ⇒ **不是同一个被服务的模型**。
    #    我原先把 `-0731` 当作「同一模型在百炼上的 id」写进 WALLET_PREF ⇒ 派 T2 会落到另一个模型上。
    snap = re.compile(r'^(?P<base>.+?)-(?P<snap>\d{4})$')
    for line in re.findall(r"\('([a-z0-9.\-]+)',\s*'([A-Za-z0-9.\-]+)'\)", wpref):
        up, mid = line
        m3 = snap.match(mid)
        if not m3:
            continue
        base = m3.group('base')
        chk(False,
            f"⛔ WALLET_PREF 里出现快照后缀 id `{mid}`（基名 `{base}`）—— "
            f"⛔ 带快照后缀的 id 与基名**不是同一个被服务的模型**（0911 实测：token 数差一个量级 / 裸 id 403）。"
            f"⇒ 它要么单独定档，要么别进池。")
    # 缩写也不许共用
    ab = d.get('agentTitleConvention', {}).get('modelAbbr', {})
    for mid, abbr in ab.items():
        m3 = snap.match(mid)
        if m3 and ab.get(m3.group('base')) == abbr:
            chk(False, f"⛔ `{mid}` 与基名 `{m3.group('base')}` 共用缩写 `{abbr}` ⇒ 标题分不出是哪个模型")

    # 🔴 §3m 「同档换落点」分支的**豁免失效条件**
    #    SKILL 里那几行打过 `# pragma: unreachable-by-config`，理由是：
    #    每个 TIER_PEERS 的 provider **都已在该模型的 WALLET_PREF 池里** ⇒ 分支构造不出来。
    #    这条一旦不成立（= 分支重新可达），必须**删掉豁免并补用例**，⛔ 不许让豁免静默留着。
    # ⚠️ 只认**挂在代码行上**的标记（行首第一个非空字符不是 `#`）⛔ 不认散文里的提及。
    #    2026-09-24 实测：豁免撤掉后，注释里一句「它曾被标 `pragma: …`」的历史说明
    #    就让本守卫误报「必须删掉 pragma」—— 判字面不判性质（与同会话 MEMORY 索引子串误判同形）。
    #    ⭐ 与 coverage-check 的口径在「可发射行」上一致：纯注释行本来就不参与覆盖率。
    # 🔴 2026-10-06 修：本守卫原先的闸门是「§2 里**任何**代码行带 pragma」⇒ 一旦别处新加豁免
    #    （如 §3m-bis 的 free_cautions 行），它就会被无端唤醒，去报一个与它无关的旧条件
    #    （实测：deepseek-v4.1-flash 的 peer `codebuddy-code` 已不在其池里 ⇒ 误报）。⇒ 改为**按自己的行**上闸。
    _BODY = re.search(r"## 2\. 决策流程.*?```python\n(.*?)\n```", S, re.S).group(1)
    _SM_LINES = [l for l in _BODY.splitlines()
                 if ('tier_substitutions.append' in l or '_alt = next(' in l)]
    if any('# pragma: unreachable-by-config' in l for l in _SM_LINES):
        _wp = re.search(r"WALLET_PREF = \{(.*?)\n\}", S, re.S).group(1)
        def _pairs(block):
            out = {}
            for mm in re.finditer(r"'([a-z0-9.\-]+)':\s*\[(.*?)\]", block, re.S):
                out[mm.group(1)] = re.findall(r"\('([^']+)',\s*'([^']+)'\)", mm.group(2))
            return out
        for _model, _peers in sk_peers.items():
            _pool_provs = {u2 for u2, _ in _pairs(_wp).get(_model, [])}
            _extra = sorted({u2 for u2, _ in _peers} - _pool_provs)
            chk(not _extra,
                f"⛔ `{_model}` 的 peer provider {_extra} 不在它的 WALLET_PREF 池里 ⇒ "
                f"「同档换落点」分支**重新可达** ⇒ 必须删掉 SKILL 里的 "
                f"`# pragma: unreachable-by-config` 并补用例")

    # 🔴 §3m-bis 「免费落点能力提醒」分支的**豁免失效条件**（2026-10-06 加）
    #    起因：唯一带非空 `cautionTaskTypes` 的免费条目（Space Bunny 的 D3 `concurrency_impl`）已下线，
    #    现役 hy3 / qfmodel 的 `cautionTaskTypes` 都是空集 ⇒ SKILL 里 `free_cautions.append(...)` 那行
    #    构造不出来，打了 `# pragma: unreachable-by-config`。⚠️ 一旦有免费条目的 cautionTaskTypes 非空，
    #    该分支**重新可达** ⇒ 必须删掉那行的 pragma 并补用例，⛔ 不许让豁免静默腐烂。
    # ⚠️ 与 §3m 同口径：只认挂在 `free_cautions.append` 代码行上的标记；且解析 FREE_POOL 时**剔除注释行**
    #    （378-387 行那段 📜 说明里就字面写着 `{'upstream': 'openrouter-free', …}`，不剔会把幽灵条目算进来）。
    _PRAGMA = '# pragma: unreachable-by-config'
    if any('free_cautions.append' in _l and _PRAGMA in _l for _l in _BODY.splitlines()):
        _fp = re.search(r"FREE_POOL = \[(.*?)\n\]", S, re.S)
        _src = "\n".join(_l for _l in (_fp.group(1) if _fp else '').splitlines()
                         if not _l.strip().startswith('#'))
        _hits = []
        for _seg in _src.split("{'upstream':")[1:]:
            _mm = re.search(r"'model':\s*'([^']+)'", _seg)
            _cm = re.search(r"'cautionTaskTypes':\s*\{([^}]*)\}", _seg)
            if _mm and _cm and _cm.group(1).strip():
                _hits.append(_mm.group(1))
        chk(not _hits,
            f"⛔ 免费条目 {sorted(_hits)} 的 `cautionTaskTypes` 非空 ⇒ 「免费落点能力提醒」分支"
            f"**重新可达** ⇒ 必须删掉 SKILL 里 `free_cautions.append` 那行的 "
            f"`# pragma: unreachable-by-config` 并补 pipeline-test 用例")

    # 🔴 §3n routing §0「派发链唯一真源」必须与 SKILL 实际执行的 LADDER / T0 一致
    #    起因（2026-09-24 异构审 gpt-5.5 FAIL）：routing §0 停在 09-10 前整两周 —— T0 仍是 hy4-preview、
    #    T3 仍是已全局禁用的 deepseek-v4-pro、T4 仍是别名 kimi-k3-2，而 SKILL 开头写着「以 routing 为准」。
    #    ⇒ 本脚本原先对 routing 只搜旧语、⛔ 不比结构，于是漂了没人知道。
    # ⚠️ 只抽「带 @thinking 的型号行」：§0 里每个落点都写成 `model @档位`；没有 @ 的续行（说明、箭头）⛔ 不是落点，故意不抽
    # ⚠️ 2026-09-29 改：落点 token 取「@ 之前的整段非空白」—— model id 里可以有 `/`（stealth/space-bunny-alpha），
    #    旧正则 `(?:[a-z-]+/)?([a-z0-9…]+)` 会把它切成 `space-bunny-alpha`。前缀（cb/ · or/ · qcn/）比对时再剥。
    LEVELS = r'(minimal|low|medium|high|xhigh|max|none)'
    def routing_chain(text):
        blk = re.search(r"## 0\. 派发链.*?```\n(.*?)\n```", text, re.S)
        if not blk: return None
        out, tier = {}, None
        for line in blk.group(1).splitlines():
            mt = re.match(r'(T[0-4])\s', line)
            if mt: tier = mt.group(1)
            elif line[:1].strip(): tier = None          # 顶格非 T* 行（如「兜底」）⇒ 离开阶梯
            if tier is None: continue
            for mm in re.finditer(rf'(\S+)\s+@{LEVELS}\b', line):
                out.setdefault(tier, []).append((mm.group(1), mm.group(2)))
        return out
    def _strip(tok, known):
        return next((k for k in known if tok == k or tok.endswith('/' + k)), tok)
    _rc = routing_chain(R)
    chk(_rc is not None, "routing 找不到 §0 派发链代码块")
    if _rc:
        _ladder = re.findall(r"\('([a-z0-9._\-]+)',", re.search(r"(?<![A-Z_])LADDER\s*=\s*\[(.*?)\]", S, re.S).group(1))
        # 🔴 T0 由 FREE_POOL 推（⛔ 不再匹配 `for m in (...): # T0` —— 09-29 起没有那个循环了）
        chk(bool(SK_FP), "SKILL 里找不到 FREE_POOL 字面量（T0 免费池登记表）")
        # ⭐ 连 provider 前缀一起比（审查 r2：只比 model 时 `cb/stealth/space-bunny-alpha` 这种错前缀也会通过）
        _t0_want = [(chAbbr.get(x['upstream'], '?').lower(), x['model'], x['thinking'] or 'none') for x in SK_FP]
        _t0_got = []
        for t, lv in _rc.get('T0', []):
            mm_ = _strip(t, [x['model'] for x in SK_FP])
            _t0_got.append((t[:-len(mm_) - 1].lower() if t.endswith('/' + mm_) else '', mm_, lv))
        chk(_t0_got == _t0_want,
            f"⛔ routing §0 的 T0 {_t0_got} ≠ SKILL FREE_POOL（按 priority，含思考档）{_t0_want}")
        for i, m in enumerate(_ladder):
            got = [_strip(t, _ladder) for t, _ in _rc.get(f'T{i+1}', [])]
            chk(got == [m], f"⛔ routing §0 的 T{i+1} {got} ≠ SKILL LADDER 的 {m!r}")
        # 🔴 §0 每条免费落点后面那句「avoid 算法 / 性能 / …」是**散文**，⛔ 不在上面的结构比对范围内
        #    ——审查 r3 抓到：qfmodel 新加了 perf 之后，SKILL/catalog/§2.b/§6 都同步了，唯独这行没改。
        #    ⇒ 解析这句「avoid <中文项 / 中文项>」，把中文映射回 task_type，逐条目跟 FREE_POOL 的 avoidTaskTypes 比对。
        _ZH2TT = {'算法': 'algorithm', '性能': 'perf', '架构': 'architecture'}
        _blk = re.search(r"## 0\. 派发链.*?```\n(.*?)\n```", R, re.S).group(1)
        for x in SK_FP:
            _line = next((ln for ln in _blk.splitlines() if f"/{x['model']}" in ln or ln.strip().split()[0:1] == [x['model']]), None)
            chk(_line is not None, f"⛔ routing §0 里找不到免费条目 {x['model']} 所在的行")
            if _line is None: continue
            _m = re.search(r'avoid\s+([^；;]+)', _line)
            _got_zh = set(re.findall(r'算法|性能|架构', _m.group(1))) if _m else set()
            _got_tt = {_ZH2TT[z] for z in _got_zh}
            chk(_got_tt == set(x['avoidTaskTypes']),
                f"⛔ routing §0 里 {x['model']} 的 avoid 中文列表 {sorted(_got_zh)}（⇒{sorted(_got_tt)}）"
                f" ≠ FREE_POOL.avoidTaskTypes {sorted(x['avoidTaskTypes'])}")

    # 🔴 §3k 失败形态表必须与 catalog 一致，且**必须被真正读取**
    fm = re.search(r"FAILURE_SHAPES\s*=\s*\{(.*?)\n\}", S, re.S)
    chk(fm is not None, "SKILL 里找不到 FAILURE_SHAPES")
    if fm:
        sk_fs = dict(re.findall(r"'([a-z_]+)':\s*'([a-z]+)'", fm.group(1)))
        cat_fs = d.get('failureShapes', {}).get('shapes', {})
        chk(sk_fs == cat_fs, f"失败形态表 SKILL={sk_fs} ≠ catalog={cat_fs}")
        # ⚠️ ⛔ 别硬匹配某一行字面 —— 上一版守卫就是这样，改成 f.get(...) 后它立刻假红。
        #    判据：`failed_paid_tiers_in_this_task` 的赋值表达式里必须出现 FAILURE_SHAPES。
        m2 = re.search(r"failed_paid_tiers_in_this_task = (.*?)\n(?=\S)", S, re.S)
        chk(m2 is not None and 'FAILURE_SHAPES' in m2.group(1),
            "⛔ FAILURE_SHAPES 没被 failed_paid_tiers 的计算读取 ⇒ 等于只写在散文里")
        # 🔴 缺省必须偏向【质量类】—— 缺省落到可用性类会把升档入口整条清零
        chk(m2 is not None and "'bad_output'" in m2.group(1),
            "⛔ shape 缺省必须是 'bad_output'（保留旧行为）—— 否则不带 shape 的历史失败全被忽略")
        chk('NO_RESPONSE_LIMIT' in S and 'dead_landings' in S,
            "⛔ 缺 NO_RESPONSE_LIMIT / dead_landings ⇒ 「不算做砸」会变成「原地无限重派」")
        chk('provider_affinity' in S and S.count('provider_affinity') >= 4,
            "⛔ provider_affinity 缺失或未被池排序读取（T0 碰墙必须留在同 provider）")

    # 🔴 §3j 产出校验清单必须与 catalog 一致，且**必须在 §2 里被真正读取**
    #    ⛔ 只声明一个集合不算落地 —— 那就是「规则只写在散文里」的变体。
    om = re.search(r"OUTPUT_VALIDATION_REQUIRED\s*=\s*\{(.*?)\n\}", S, re.S)
    chk(om is not None, "SKILL 里找不到 OUTPUT_VALIDATION_REQUIRED")
    if om:
        sk_ov = set(re.findall(r"'([A-Za-z0-9._\-]+)'", om.group(1)))
        cat_ov = set(d.get('outputValidationRequired', {}).get('models', []))
        chk(sk_ov == cat_ov, f"产出校验清单 SKILL={sorted(sk_ov)} ≠ catalog={sorted(cat_ov)}")
        chk(S.count('OUTPUT_VALIDATION_REQUIRED') >= 3,
            "⛔ OUTPUT_VALIDATION_REQUIRED 只被声明、没被读取 ⇒ 等于只写在散文里")
        chk('requires_output_validation = model in OUTPUT_VALIDATION_REQUIRED' in S,
            "⛔ 缺 `requires_output_validation = model in OUTPUT_VALIDATION_REQUIRED` —— 校验要求必须算进决策结果")

    # 🔴 §3i 全局禁用集必须与 catalog 一致（0910 新增那一层）
    gm = re.search(r"BLOCKED_MODELS_ANY_PROVIDER\s*=\s*\{(.*?)\}", S, re.S)
    chk(gm is not None, "SKILL 里找不到 BLOCKED_MODELS_ANY_PROVIDER")
    if gm:
        sk_any = set(re.findall(r"'([A-Za-z0-9._\-]+)'", gm.group(1)))
        cat_any = set(d.get('blockedModelsAnyProvider', {}).get('models', []))
        chk(sk_any == cat_any, f"全局禁用集 SKILL={sorted(sk_any)} ≠ catalog={sorted(cat_any)}")
        # ⛔ 全局禁用的型号⛔不得同时留在 LADDER / WALLET_PREF / TIER_PEERS 里（否则自动链路会去探活它）
        for mid in sorted(sk_any):
            chk(mid not in ladder, f"⛔ `{mid}` 已全局禁用，却仍在 LADDER 里 ⇒ 自动升档会探活它")
            wp_keys = set(re.findall(r"^\s*'([a-z0-9.\-]+)':\s*\[", wpref, re.M))
            chk(mid not in wp_keys, f"⛔ `{mid}` 已全局禁用，却仍是 WALLET_PREF 的键 ⇒ 自动链路会探活它")
            chk(mid not in sk_peers, f"⛔ `{mid}` 已全局禁用，却仍是 TIER_PEERS 的键")

    # 🔴 §3h 屏蔽必须覆盖该型号【在 catalog 里挂过的所有可达 provider】—— ⛔ 不靠人记得写全
    #    2026-09-10 异构审查（gpt-5.5）抓到：deepseek-v4-pro 漏了 volcengine-chat，
    #    而它在 EXEMPT_PROVIDERS 里 ⇒ 显式指定就能绕过 P0；SKILL 注释当时还写着「四个 provider 全写」。
    #    ⇒ 覆盖面必须由 **catalog 的 providers 表**推出来，⛔ 不能人肉列举。
    wl = re.search(r"WHITELIST\s*=\s*\{(.*?)\n\}", S, re.S)
    sk_wl = ({km.group(1): set(re.findall(r"'([A-Za-z0-9._/\-]+)'", km.group(2)))
              for km in re.finditer(r"'([a-z0-9.\-]+)':\s*\[(.*?)\]", wl.group(1), re.S)}
             if wl else {})
    dm = re.search(r"DISABLED_PROVIDERS\s*=\s*\[(.*?)\]", S, re.S)
    dis = set(re.findall(r"'([a-z0-9.\-]+)'", dm.group(1))) if dm else set()
    ARCHIVED = {'jdcloud-joyagent'}          # 配置已归档、不在 pi 里 ⇒ 派不出去
    # 🔴 ⛔ 只对**全局禁用**的型号要求「所有 provider 都覆盖」——
    #    provider-keyed 表里也有**正当的按家屏蔽**（0911：`deepseek-v4-flash` 只在百炼屏蔽，
    #    因为百炼上它是 403 死路径，而它在火山两套餐上照常是 T2 主力）。
    #    ⚠️ 原先这里对所有被屏蔽 id 都要求全覆盖 ⇒ 会把这种正当用法判成漏口（假红）。
    for mid in sorted(cat_any):
        mdl = d.get('models', {}).get(mid)
        if not isinstance(mdl, dict):
            continue                          # 型号不在 models 表里（如 doubao-* / glm-latest）⇒ 无 providers 可推
        for prov in (k for k in (mdl.get('providers') or {}) if not k.startswith('_')):
            if prov in dis or prov in ARCHIVED:
                continue                      # provider 级已停用，屏蔽名单不必重复
            if prov in sk_wl and mid not in sk_wl[prov]:
                continue                      # 白名单本身就拦住了（⚠️ 这里是「不必再断言」，⛔ 不是「不许屏蔽」）
            chk(mid in cat_blk.get(prov, set()),
                f"⛔ 屏蔽漏口：`{mid}` 在 catalog 里挂着 provider `{prov}`，"
                f"但 blockedModels['{prov}'] 里没有它 ⇒ 显式 --provider {prov} --model {mid} 可绕过 P0")

    # ⛔ 被屏蔽的型号不得出现在 §3.2c 的「降级阶梯」表里（2026-10-06 起 §3.2c 是 codex 通道 + 降级阶梯；
    #    旧「可用异族评审 … 已屏蔽」清单已随 copilot 通道死亡而删除）
    # ⚠️ 取块判据：从「降级阶梯」标题到「copilot 全族已进」之间的表格区。
    L = S.splitlines()
    try:
        a = next(i for i, l in enumerate(L) if '**降级阶梯**（' in l)
        b = next(i for i, l in enumerate(L[a:], a) if 'copilot 全族已进' in l)
        review_block = '\n'.join(L[a:b])
    except StopIteration:
        review_block = ''; chk(False, "§3.2c 找不到「**降级阶梯**（… copilot 全族已进」这一块")
    for mid in sk_blk.get('github-copilot', ()):
        chk(f'`{mid}`' not in review_block, f"⛔ 被屏蔽的 {mid} 仍列在 §3.2c 降级阶梯里")
    # ⛔ copilot 已不在豁免集 —— §3.2c 现行规则区若还写「copilot 在豁免集」就是残留
    chk('github-copilot' not in sk,
        "⛔ github-copilot 仍 in EXEMPT_PROVIDERS —— 2026-10-06 起全族已死，provider 级也必须拦")

# ── 3g. 🔴 pi 配置里的【无版本别名】必须已进 BLOCKED_MODELS（用户 2026-09-10）──
#    ⚠️ 这条是**结构性**的：⛔ 不靠人记得屏蔽，而是扫 ~/.pi/agent/models.json 里所有
#       以 -latest / latest 结尾的 id，逐个断言它已被拦。将来新上的别名会自动被抓。
#    ⚠️ 豁免 provider ⛔ 不能靠「从白名单删掉」来拦（它们本来就不枚举）⇒ 只能靠 BLOCKED_MODELS。
if pi:
    import re as _re
    sk_blk_all = {}
    _m = _re.search(r"BLOCKED_MODELS\s*=\s*\{(.*?)\n\}", S, _re.S)
    if _m:
        for km in _re.finditer(r"'([a-z0-9.\-]+)':\s*\{(.*?)\}", _m.group(1), _re.S):
            sk_blk_all[km.group(1)] = set(_re.findall(r"'([A-Za-z0-9._\-]+)'", km.group(2)))
    for pname, pconf in pi.get('providers', {}).items():
        ms = pconf.get('models')
        ids = list(ms) if isinstance(ms, dict) else [
            (x.get('id') if isinstance(x, dict) else x) for x in (ms or [])]
        for mid in ids:
            if isinstance(mid, str) and _re.search(r'(^|[-_])latest$', mid):
                chk(mid in sk_blk_all.get(pname, set()),
                    f"⛔ `{pname}/{mid}` 是**无版本别名**却没进 BLOCKED_MODELS —— "
                    f"豁免 provider 只能靠屏蔽名单拦，⛔ 光在文档里写「不许派」拦不住")

# 🔴 顶层 `pi` ⛔ 不得被当成豁免 provider —— 它是【宿主】，豁免它会让
#    `pi/jdcloud-joyagent/...` 整条绕过 upstream 校验（0909 第 6 轮审查；⚠️ 第一版守卫没覆盖，
#    是靠破坏场景实测发现漏检的 —— 「守卫通过」⛔ 不等于「守卫有用」）。
PI_EXEMPT = re.compile(r'(豁免|EXEMPT)[^\n]{0,40}\bpi\b|\bpi\b[^\n]{0,20}(豁免|EXEMPT)')
SAFE_PI   = re.compile(r'不是顶层|宿主|split_provider|⛔ ?不该在|不得|not in')
for fn, txt in CUR.items():
    for ln, line in enumerate(txt.splitlines(), 1):
        if PI_EXEMPT.search(line) and not SAFE_PI.search(line):
            chk(False, f"{fn}:{ln} 把顶层 `pi` 说成豁免 provider —— ⛔ pi 是宿主，"
                       f"豁免它会让 pi/<被禁 upstream>/* 绕过校验；校验对象必须是 split_provider() 后的 upstream")

# LAST_RESORT 三份口径一致
for fn, txt in list(CUR.items()):
    chk('claude-sonnet-5' in txt, f"{fn} ⛔ 没提 LAST_RESORT claude-sonnet-5")
lr = d.get('claudeModels', {}).get('claude-sonnet-5', {}).get('lastResort')
chk(bool(lr), "catalog 缺 claudeModels.claude-sonnet-5.lastResort")
if lr:
    chk(lr.get('thinking') == 'max', f"LAST_RESORT thinking 应为 max，实际 {lr.get('thinking')}")
    chk(lr.get('paseoProvider') == 'claude/claude-sonnet-5', "LAST_RESORT paseoProvider 不对")
    chk("LAST_RESORT = ('claude', 'claude-sonnet-5', 'max')" in S,
        "SKILL 的 LAST_RESORT 常量与 catalog 不一致")

# ── 3o. 🔴 T0 免费池：SKILL FREE_POOL ⇔ catalog freePool.entries，且每一条都真能派出去（2026-09-29）──
#    ⚠️ 登记表的承诺是「以后只改表」⇒ 表里任何一条写错（白名单漏加 / 缩写漏配 / thinking 口径不一），
#       派发时就会在 validate() 或拼标题那一步才炸 ⇒ 必须在这里提前拦。
FP_SEL = ('upstream', 'model', 'priority', 'freeUntil', 'thinking', 'multimodal',
          'avoidTaskTypes', 'cautionTaskTypes', 'retainsData', 'allowInSensitiveWorkspace')
FP_CAT_ONLY = ('creditRecord', 'verifyVia', 'evalRef', 'note')     # ⛔ 只在 catalog（不双写）
def _fp_norm(x):
    return {k: (sorted(x[k]) if isinstance(x.get(k), (set, list, tuple)) else x.get(k)) for k in FP_SEL}
cat_fp = sorted(d.get('freePool', {}).get('entries', []), key=lambda x: x.get('priority', 0))
chk(bool(cat_fp), "catalog 缺 freePool.entries")
chk([_fp_norm(x) for x in SK_FP] == [_fp_norm(x) for x in cat_fp],
    f"FREE_POOL SKILL≠catalog: SKILL={[_fp_norm(x) for x in SK_FP]} catalog={[_fp_norm(x) for x in cat_fp]}")
for x in cat_fp:
    miss = [k for k in FP_SEL + FP_CAT_ONLY if k not in x]
    chk(not miss, f"freePool 条目 {x.get('upstream')}/{x.get('model')} 缺字段 {miss}")
    chk(bool(x.get('verifyVia')), f"freePool {x.get('model')} 的 verifyVia 为空 —— 窗口过期后用户无从复核")
_prios = [x['priority'] for x in SK_FP]
chk(len(_prios) == len(set(_prios)), f"⛔ FREE_POOL priority 重复 {_prios} ⇒ 挑选顺序不确定")
_cap = set(re.findall(r"'([a-z_]+)'", re.search(r"CAPABILITY_BLOCKERS\s*=\s*\{(.*?)\}", S).group(1)))
_nt_line = re.search(r"^NO_THINKING_MODELS\s*=\s*(.*)$", S, re.M).group(1)
_nothink_base = set(re.findall(r"'([^']+)'", re.search(r"\{(.*?)\}", _nt_line).group(1)))
# ⭐ 免费条目那部分由 FREE_POOL 推（thinking=None）⇒ 断言「确实是推出来的」，⛔ 不是又手写了一份
chk("for e in FREE_POOL if e['thinking'] is None" in _nt_line,
    "⛔ NO_THINKING_MODELS 不再由 FREE_POOL 推导 ⇒ 新增无思考档的免费模型会被收尾补成 xhigh")
_pihosted = set(re.findall(r"'([a-z0-9.\-]+)'", re.search(r"PI_HOSTED\s*=\s*\((.*?)\)", S, re.S).group(1)))
_wl_sk = {km.group(1): set(re.findall(r"'([A-Za-z0-9._/\-]+)'", km.group(2)))
          for km in re.finditer(r"'([a-z0-9.\-]+)':\s*\[(.*?)\]",
                                re.search(r"WHITELIST\s*=\s*\{(.*?)\n\}", S, re.S).group(1), re.S)}
_dis = set(re.findall(r"'([a-z0-9.\-]+)'", re.search(r"DISABLED_PROVIDERS\s*=\s*\[(.*?)\]", S, re.S).group(1)))
_blk_any = set(re.findall(r"'([A-Za-z0-9._/\-]+)'", re.search(r"BLOCKED_MODELS_ANY_PROVIDER\s*=\s*\{(.*?)\}", S).group(1)))
from datetime import datetime as _DT
_r2b = re.search(r"### 2\.b .*?(?=\n### )", R, re.S)
_r2b = _r2b.group(0) if _r2b else None
chk(_r2b is not None, "routing 找不到 §2.b 能力短板表")
# ⑨ evalRef 必须指向 catalog 里真实存在的测评记录（`a · b` 多个、`a → 子键` 取 a）
for x in cat_fp:
    for part in str(x.get('evalRef', '')).split(' · '):
        head = part.split(' → ')[0].strip()
        chk(head in d, f"⛔ freePool {x.get('model')} 的 evalRef `{head}` 在 catalog 里不存在")
# ⑩ probe-models.sh 的默认清单必须以免费池三条（按 priority）打头 —— 否则「派前先探活」探不到免费档
_P = (B / 'scripts/probe-models.sh').read_text()
_def = re.search(r"^DEFAULT=\((.*?)\)", _P, re.S | re.M)
_def_ids = re.findall(r"\S+", _def.group(1)) if _def else []
_want = [f"{x['upstream']}/{x['model']}" for x in SK_FP]
chk(_def_ids[:len(_want)] == _want,
    f"⛔ probe-models.sh DEFAULT 前 {len(_want)} 项 {_def_ids[:len(_want)]} ≠ FREE_POOL 按 priority {_want}")
# ⑬ 🔴 freeUntil=None（截止未公布）的条目必须自带「已计费」探测 —— 豁免自带失效条件（09-11「答得动 ≠ 还免费」）
#    官方说「结束时间将提前在公告页公布」，agent 不会去读那个页面；免费一结束模型照样答得动，只是开始扣费
#    ⇒ 探活一路绿、一直被当免费用。直接证据：qcn CLI JSON 的 total_credits；OpenRouter 响应的 usage.cost。
#    cb 返回里其实有 rawUsage.credit（2026-10-02 实测，推翻了我之前写的「cb 没有费用字段」），但探活脚本**还没读它**
#    ⇒ cb 条目⛔不许写 None（要么写明确截止日，要么先把 rawUsage.credit 接进探活再放开）。
def _code_only(text):
    """去掉整行注释与行尾注释（`#` 前的引号配平才算注释；粗略，足够挡「注释里留关键字」）。⛔ 不是完整的 bash / python 解析器。"""
    out = []
    for ln in text.splitlines():
        if ln.lstrip().startswith('#'):
            continue
        cut = next((m.start() for m in re.finditer('#', ln)
                    if ln[:m.start()].count("'") % 2 == 0 and ln[:m.start()].count('"') % 2 == 0), None)
        out.append(ln if cut is None else ln[:cut])
    return '\n'.join(out)
_PC = _code_only(_P)
# upstream（前缀）→ 探活脚本【代码】里必须同时出现的令牌：读哪个字段 / 已计费分支的输出 / 走统一判定函数
#   ⚠️ r4 审查：只查「文本里出现 total_credits」，把已计费分支注释掉、关键字留在注释里就能过 ⇒ 改成只看非注释代码，
#      且要求已计费分支的 FAILM 输出本身还在。⚠️ 仍是静态检查：行为由 probe-models-test.sh 钉住（注入验证里两者各有用例）。
_DETECT = {'codebuddy-code': ('rawUsage.credit', '已开始计费：rawUsage.credit=', 'rawUsage.credit', 'walk('),
           'qoderclicn':  ('total_credits', '已开始计费：total_credits=', '无法确认免费状态：total_credits', 'classify('),
           'openrouter':  ("'cost'",        '已开始计费：usage.cost=',    '无法确认免费状态：响应里 usage.cost', 'classify(')}
for x in SK_FP:
    if x['freeUntil'] is None:
        _toks = next((t for pre, t in _DETECT.items() if x['upstream'].startswith(pre)), None)
        _miss = [t for t in (_toks or ()) if t not in _PC]
        chk(_toks is not None and not _miss,
            f"⛔ {x['upstream']}/{x['model']} freeUntil=None（截止未公布），但探活脚本的【代码】里没有完整的「已计费」探测"
            f"（缺 {_miss or '整个 upstream 的探测'}）—— 免费结束后它照样答得动、只是开始扣费 ⇒ 要么给 probe-models.sh 加探测，要么写明确截止日")
_qm = re.search(r"^QCN\s*=\s*(\{[^}]*\})", _P, re.M)
_qcn = ast.literal_eval(_qm.group(1)) if _qm else None
chk(_qcn is not None, "⛔ probe-models.sh 里找不到 QCN 映射（Paseo id → (CLI 名, 是否免费条目)）")
if _qcn is not None:
    _qfree = {k for k, (_, fr) in _qcn.items() if fr}
    _fpq = {x['model'] for x in SK_FP if x['upstream'] == 'qoderclicn'}
    chk(_qfree == _fpq, f"⛔ probe-models.sh QCN 里标「免费」的 {sorted(_qfree)} ≠ FREE_POOL 的 qoderclicn 条目 {sorted(_fpq)} ⇒ 新免费条目没有计费探测")
# ⑭ 🔴 cb 白名单里的每个型号都必须在**最新一份**费率快照里有价（2026-10-02）：cb 按 credits 计费，是真金白银；
#    「加白名单忘了记价」会让一个没有价格依据的型号变成可派发（新增 space-bunny 时这条是**先写的守卫**，加白名单当场变红）。
_cr = {k: v for k, v in d.items() if re.fullmatch(r'cbCreditRates_\d{8}', k)}
chk(bool(_cr), "catalog 没有 cbCreditRates_YYYYMMDD 费率快照")
if _cr:
    _cr_latest = max(_cr)
    _cr_rates = _cr[_cr_latest].get('rates', {})
    _unpriced = sorted(m for m in d['whitelist'].get('codebuddy-code', []) if m not in _cr_rates)
    chk(not _unpriced, f"⛔ cb 白名单里这些型号在最新费率快照 {_cr_latest} 里没有价格: {_unpriced}")
    # ⑮ 限时折扣到期提醒（⚠️ 只警告，⛔ 不致红）：折扣一过价格就失效，这里的数字不能一直当现价读
    for _m, _r in _cr_rates.items():
        _du = _r.get('discountUntil') if isinstance(_r, dict) else None
        if _du:
            # 官方公告是日粒度（「10 月 2 日至 10 月 7 日」）⇒ 约定：discountUntil 当天 23:59 截止，本机本地时区，闭区间。
            #   ⚠️ 若将来字段带时间 / 时区，这里的拼接会坏，到时要改成完整 ISO 时间
            warn(_DT.now() <= _DT.fromisoformat(_du + 'T23:59'),
                 f"cb 型号 {_m} 的限时折扣已过 discountUntil={_du}（{_cr_latest} 快照）—— 折后价未知，核对 /model 面板或探活返回的 rawUsage.credit 后更新快照")
# ⑪ catalog 里的旧免费链（审查 r2：反残留正则只拦散文，catalog 的数值 / 布尔字段拦不住）⇒ 结构性比对
_ladder_ids = re.findall(r"\('([a-z0-9._\-]+)',", re.search(r"(?<![A-Z_])LADDER\s*=\s*\[(.*?)\]", S, re.S).group(1))
_et = d.get('dispatchDefaults', {}).get('entryTier', {})
for k, v in _et.items():
    if not isinstance(v, dict): continue
    chk('skipFreeTier' not in v, f"⛔ entryTier.{k} 仍有 skipFreeTier（整档跳过）—— 09-29 起按条目：用 skipFreeEntries")
    if 'skipFreeEntries' in v:
        _want_skip = [x['model'] for x in SK_FP if k in x['avoidTaskTypes']]
        chk(v['skipFreeEntries'] == _want_skip,
            f"⛔ entryTier.{k}.skipFreeEntries {v['skipFreeEntries']} ≠ 由 FREE_POOL avoid 推出的 {_want_skip}")
_rule = d.get('dispatchDefaults', {}).get('escalation', {}).get('rule', '')
_pos = [_rule.find(x) for x in [x['model'] for x in SK_FP] + _ladder_ids]
chk(all(p >= 0 for p in _pos) and _pos == sorted(_pos),
    f"⛔ dispatchDefaults.escalation.rule 与 FREE_POOL + LADDER 的顺序不一致：{_rule[:120]}")
# ⚠️ 上面只查「型号按序出现」，光这样能让「LAST_RESORT 无条件可用」这类错误描述蒙混过关（审查 r3 指出）。
#    ⇒ 额外钉两条历史上真出过错的措辞（0909 曾把 LAST_RESORT 当 T5 自动纳入升档；09-29 前 T0 曾是单模型整档跳过）：
chk('仅可用性耗尽' in _rule or 'LAST_RESORT' not in _rule,
    "⛔ escalation.rule 提到 LAST_RESORT 却没有「仅可用性耗尽」这类限定 —— 会让人以为它是阶梯里普通一档")
chk('逐条按条目判' in _rule or 'FREE_POOL' not in _rule,
    "⛔ escalation.rule 提到 FREE_POOL 却没说明是逐条判 —— 会让人以为撞额度会跳过整个 T0")
# 🔴 `selectableByDefault=true` 的型号必须真在某条自动路径上（阶梯 / 池 / 同档替代 / 免费池），且⛔不许是被禁型号
#    —— hy4-preview 09-15 弃用后仍标 true + dispatchRank 1，agent 读数值字段会当它是第一顺位（审查 r2）
_auto = set(_ladder_ids) | {x['model'] for x in SK_FP}
_auto |= {mid for _u, mid in re.findall(r"\('([^']+)',\s*'([^']+)'\)", re.search(r"WALLET_PREF = \{(.*?)\n\}", S, re.S).group(1))}
_auto |= {mid for _u, mid in re.findall(r"\('([^']+)',\s*'([^']+)'\)", re.search(r"TIER_PEERS\s*=\s*\{(.*?)\n\}", S, re.S).group(1))}
for mid, ent in d.get('models', {}).items():
    if isinstance(ent, dict) and ent.get('selectableByDefault') is True:
        chk(mid in _auto, f"⛔ models['{mid}'].selectableByDefault=true，但它不在任何自动路径上（阶梯/池/同档/免费池）")
        chk(mid not in _blk_any, f"⛔ models['{mid}'] 已全局禁用却仍 selectableByDefault=true")
for x in SK_FP:
    u, m = x['upstream'], x['model']
    # ⑫ catalog-only 字段⛔不许在 SKILL 里双写（双写就会漂）
    _dup = [k for k in FP_CAT_ONLY + ('quota', 'userDecisions') if k in x]
    chk(not _dup, f"⛔ SKILL FREE_POOL 的 {m} 双写了 catalog-only 字段 {_dup}")
    # ① 能过 validate()：白名单型 provider 必须列了它；否则必须在豁免集；且⛔不在停用 / 全局禁用里
    chk(u not in _dis, f"⛔ 免费条目 {u}/{m} 的 provider 已停用")
    chk(m not in _blk_any, f"⛔ 免费条目 {m} 已全局禁用")
    chk((u in _wl_sk and m in _wl_sk[u]) or (u not in _wl_sk and u in sk),
        f"⛔ 免费条目 {u}/{m} 过不了 validate()：白名单没列它，provider 也不在豁免集")
    # ② avoid 只许写能力类 —— 否则 --free 放宽的语义就不成立（§2 里有同一条 assert）
    chk(set(x['avoidTaskTypes']) <= _cap,
        f"⛔ {m} 的 avoidTaskTypes {sorted(x['avoidTaskTypes'])} 超出能力类 {sorted(_cap)}")
    chk(not (set(x['avoidTaskTypes']) & set(x['cautionTaskTypes'])),
        f"⛔ {m} 同一任务类既 avoid 又 caution —— 自相矛盾")
    # ③ 手写的那部分⛔不许与条目矛盾：条目说有思考档，手写集合却把它列成无思考档 ⇒ 收尾会把档位置空
    chk(not (x['thinking'] is not None and m in _nothink_base),
        f"⛔ {m}: 条目 thinking={x['thinking']!r}，但被手写进 NO_THINKING_MODELS")
    # ④ 标题缩写（派发时拼 `· 渠道-模型`）
    chk(u in chAbbr and m in mdAbbr, f"⛔ 免费条目 {u}/{m} 缺渠道或模型缩写")
    # ⑤ 🔴 豁免自带失效条件：D2（用户 09-29）之后没有条目需要「敏感目录闸门」，所以**没写闸门代码**。
    #    一旦出现「会留存数据 且 不许进公司目录」的条目，这个前提就不成立 ⇒ 必须先实现闸门再加条目。
    chk(not (x['retainsData'] is True and not x['allowInSensitiveWorkspace']),
        f"⛔ {m} 标了 retainsData=True 且不允许敏感目录，但 §2 **没有**敏感目录闸门 —— 先实现闸门再加这条")
    # ⑥ pi 宿主的免费落点必须真在 pi 配置里注册了（否则 Paseo 串 pi/<u>/<m> 派不出去）
    if pi and u in _pihosted:
        _ids = [mm.get('id') for mm in pi.get('providers', {}).get(u, {}).get('models', [])]
        chk(m in _ids, f"⛔ 免费条目 {u}/{m} 不在 ~/.pi/agent/models.json 的 {u} 里")
    # ⑧ routing §2.b 的 avoid 表必须与条目一致（审查 09-29：只比了 SKILL⇔catalog，散文表会漂）
    _row = re.search(rf"^\| `{re.escape(m)}` \| ([^|]*)\|", _r2b, re.M) if _r2b else None
    chk(_row is not None, f"⛔ routing §2.b 表里没有 `{m}` 这一行")
    if _row:
        chk(set(re.findall(r"`([a-z_]+)`", _row.group(1))) == set(x['avoidTaskTypes']),
            f"⛔ routing §2.b `{m}` 的 avoid 列 {sorted(re.findall(r'`([a-z_]+)`', _row.group(1)))} ≠ 条目 {sorted(x['avoidTaskTypes'])}")
    # ⑦ 截止已过 ⇒ ⚠️ 只提醒（逻辑上会自动跳过 / 走复核），⛔ 不致失败
    if x['freeUntil']:
        warn(_DT.now() <= _DT.fromisoformat(x['freeUntil']),
             f"免费条目 {u}/{m} 已过 freeUntil={x['freeUntil']} —— 该延期就更新、该下线就删条目")

# ── 3p. 🔴 各任务类型的「付费起步档」：SKILL 的 ENTRY + LADDER（可执行的权威）⇒ catalog entryTier / routing §6 两张表 ──
#    起因（2026-10-02）：09-10 并发两类从 T2 改回 T1（ENTRY 只剩 algorithm/perf），SKILL 与 pipeline-test 都跟着改了，
#    可 catalog.entryTier.concurrency_* 与 routing §6 两张表一直写着 T2 —— 三周没人发现：这几处是散文 / 数据字段，没有任何机器比对它们。
#    （同一形状：09-29 r3 抓到的「qfmodel avoid 漏写 perf」。）
_em = re.search(r"^ENTRY\s*=\s*(\{[^}]*\})", S, re.M)
_entry = ast.literal_eval(_em.group(1)) if _em else None
chk(_entry is not None, "SKILL 里找不到 ENTRY 字面量")
if _entry is not None:
    _L = re.findall(r"\('([a-z0-9._\-]+)',", re.search(r"(?<![A-Z_])LADDER\s*=\s*\[(.*?)\]", S, re.S).group(1))
    def _tier_of(code):             # 付费起步档编号 1..4（ENTRY 缺省 0 ⇒ T1）
        return _entry.get(code, 0) + 1
    _n_cat = 0
    for code, v in d.get('dispatchDefaults', {}).get('entryTier', {}).items():       # ① catalog entryTier
        if not isinstance(v, dict) or 'paidEntry' not in v: continue
        _n_cat += 1
        chk(v['paidEntry'] == _L[_tier_of(code) - 1],
            f"⛔ catalog entryTier.{code}.paidEntry={v['paidEntry']!r} ≠ SKILL ENTRY/LADDER 推出的 T{_tier_of(code)}={_L[_tier_of(code) - 1]!r}")
    chk(_n_cat >= 5, f"⛔ 只解析到 {_n_cat} 条 entryTier —— 守卫空转")
    _s6 = re.search(r"## 6\. 任务分类 → 落点.*?(?=\n## 7\.)", R, re.S)                  # ② routing §6 两张表
    chk(_s6 is not None, "routing 找不到 §6")
    if _s6:
        _n_main = _n_split = 0
        for row in _s6.group(0).splitlines():
            if not row.startswith('|'): continue
            cols = [c.strip() for c in row.strip().strip('|').split('|')]
            cm = re.search(r'`([a-z_]+)`', cols[0])
            code = cm.group(1) if cm else ('default' if cols[0] == '默认' else None)
            if code is None: continue
            if len(cols) == 3:                                    # 主表：代号 | 识别关键词 | 落点
                tm = re.search(r'→\s*\*{0,2}T([1-4])', cols[2])
                if tm:
                    _n_main += 1
                    chk(int(tm.group(1)) == _tier_of(code),
                        f"⛔ routing §6 主表 `{code}` 落点写 T{tm.group(1)}，SKILL ENTRY 推出 T{_tier_of(code)}")
            elif len(cols) == 4:                                  # 拆分表：代号 | 跳过哪些免费条目 | 付费起步档 | 依据
                tm = re.search(r'\*\*T([1-4])\*\*', cols[2])
                if tm:
                    _n_split += 1
                    chk(int(tm.group(1)) == _tier_of(code),
                        f"⛔ routing §6 拆分表 `{code}` 付费起步档写 T{tm.group(1)}，SKILL ENTRY 推出 T{_tier_of(code)}")
        chk(_n_main >= 8 and _n_split >= 6, f"⛔ routing §6 只解析到主表 {_n_main} 行 / 拆分表 {_n_split} 行 —— 守卫空转")

# ── 4. 🔴 伪代码结构：单一线性管线 ──
body = re.search(r"## 2\. 决策流程.*?```python\n(.*?)\n```", S, re.S).group(1)
for fn in ('split_provider', 'normalize_provider', 'validate', ):
    chk(f'def {fn}' in body, f"缺 {fn}()")
chk('goto' not in body, "⛔ 伪代码里不许有 goto（会跳过初始化）")
# 提前 return 只允许 helper 函数内。2026-09-09 起顶层【零例外】——
# 原先 --free 的 delegate 出口随 rift-free 一起删除了。
def strip_comment(l):            # ⚠️ 必须剥注释：注释里写「⛔ 不 return」会被误判
    return l.split('#', 1)[0]
code = [strip_comment(l) for l in body.split('\n')]
in_fn = False; top_returns = []
for l in code:
    if re.match(r'^def ', l): in_fn = True; continue
    if l.strip() and not l.startswith((' ', '\t')): in_fn = False
    if in_fn: continue                                   # 函数体内的 return 合法
    if re.search(r'\breturn\b', l):
        top_returns.append(l.strip())
chk(not top_returns, f"⛔ 顶层提前 return（会绕过统一收尾）: {top_returns[:2]}")

# 🔴 「变量用了但没赋值点」—— 第三轮栽在 scope / channel 上
USED = set(re.findall(r"\b([a-z_][a-z0-9_]*)\b(?=\s*[),])", body))
for var in ('scope', 'channel', 'thinking', 'task_type', 'upstream', 'model',
            'want_free', 'CAPABILITY_BLOCKERS'):   # 0909: --free 改造引入，别再漏检
    chk(re.search(rf"^\s*{var}\s*=|,\s*{var}\s*=|{var},.*=", body, re.M) is not None,
        f"⛔ 变量 `{var}` 被使用但找不到赋值点")
for dangling in ('pick_provider_for', 'default_model_for'):
    chk(dangling not in body, f"⛔ {dangling} 是悬空引用")
# 显式值只读不写
chk('explicit_model' in body and 'explicit_upstream' in body,
    "⛔ 必须用 explicit_* 保存用户显式值，否则会被阶梯覆盖")
chk(re.search(r"^\s*explicit_(model|upstream|thinking)\s*=", body, re.M) is not None,
    "explicit_* 必须有赋值点")
chk(len(re.findall(r"^\s*explicit_model\s*=", body, re.M)) == 1,
    "⛔ explicit_model 只能赋值一次（只读不写）")

# ── 5. 审查按规模分流，无「审查整类 → pi -p」残留 ──
chk('is_large_review' in body, "P4/收尾未按规模分流")
for f, n in ((S, 'SKILL'), (R, 'routing')):
    for pat in ('只读/短/审查类', '只读 / 短 / 审查类'):
        chk(pat not in f, f"{n} 仍写「审查类→pi -p」")
chk('审查=pi -p Copilot' not in json.dumps(d, ensure_ascii=False), "catalog matrix 仍写审查→pi -p")

# ── 6. providers map：⚠️ 这里查的是【归档映射仍在】，⛔ 不是「京东是首选」 ──
#    京东 2026-09-09 已停用，但 catalog 保留它的 provider 映射以便将来恢复（见 whitelist._jdcloudNote）。
#    ⛔ 与 §3 的「停用 provider 不得残留在 WHITELIST / WALLET_PREF」不矛盾：
#       那条管的是【会被派发选中的路径】，本条管的是【归档资料】。
chk('volcengine-coding' in d['models']['glm-5.3-flash']['providers'], "glm-5.3-flash.providers 缺火山")
chk('jdcloud-joyagent' in d['models']['deepseek-v4-pro']['providers'], "deepseek-v4-pro.providers 丢了京东的【归档】映射（⛔ 不是说它是首选）")

# ── 7. pi 侧配置（本机才查） ──
if pi:
    # 🔴 2026-10-06 起预期状态：pi 配置里【没有】github-copilot（用户删除 Copilot 凭据）。
    #    ⛔ 留着 provider 条目只会让 pi --list-models 显示一排调不通的模型 ⇒ 出现即警告。
    cop_prov = pi.get('providers', {}).get('github-copilot')
    if cop_prov is not None:
        w.append("⚠️ pi 配置里仍有 github-copilot —— 2026-10-06 起凭据已删、全族已屏蔽，"
                 "这个 provider 条目只会误导（模型全部调不通）。若是有意恢复，先撤销 BLOCKED_MODELS 全族屏蔽。")
        chk(not any(m['id'].startswith('claude') for m in cop_prov['models']), "pi Copilot 仍有 claude")
    for p_ in ('volcengine-coding', 'volcengine-agent-plan'):
        chk('glm-5.3-flash' in [m['id'] for m in pi['providers'][p_]['models']],
            f"pi {p_} 缺 glm-5.3-flash")

# ── 8. codex 审查通道：RX 单一真源 + catalog 现行字段⛔不得指向已死 copilot（2026-10-06 异构审 P1-2/P1-4）──
def _rx_of(txt, pat):
    m = re.search(pat, txt)
    return m.group(1) if m else None

_PM = (B/'scripts'/'probe-models.sh').read_text()
_rx_skill = _rx_of(S, r"CODEX_EXHAUSTED_RX\s*=\s*r'([^']*)'")
_rx_script = _rx_of(_PM, r"CODEX_EXHAUSTED_RX_DEFAULT='([^']*)'")
chk(_rx_skill is not None, "SKILL.md 缺 CODEX_EXHAUSTED_RX（codex 额度耗尽签名）")
chk(_rx_script is not None, "probe-models.sh 缺 CODEX_EXHAUSTED_RX_DEFAULT")
if _rx_skill and _rx_script:
    chk(_rx_skill == _rx_script,
        f"CODEX_EXHAUSTED_RX 单一真源不一致：SKILL={_rx_skill!r} vs probe-models.sh={_rx_script!r}")
    # 🔴 锚定纪律：⛔ 裸 401/429 —— codex 正常输出就含 tokens used: 14290 / elapsed 4012ms / (4290 tokens)
    _noise = "turn 1 completed (4290 tokens)\nelapsed 4012ms\ntokens used: 14290"
    chk(not re.search(_rx_skill, _noise, re.I),
        f"CODEX_EXHAUSTED_RX 命中正常输出噪声（裸 401/429）⇒ 会把健康通道判成额度耗尽：{_rx_skill!r}")
    chk(bool(re.search(_rx_skill, "ERROR: Your workspace is out of credits.", re.I)),
        f"CODEX_EXHAUSTED_RX 认不出真实额度耗尽原文：{_rx_skill!r}")
    chk(bool(re.search(r"REVIEW_FALLBACK_LADDER\s*=", S)) and S.count('REVIEW_FALLBACK_LADDER') >= 2,
        "REVIEW_FALLBACK_LADDER 只有常量定义、没有可执行落点（异构审 P1-3）")

_rc = d.get('dispatchDefaults', {}).get('reviewChannel', {})
chk(_rc.get('provider') == 'codex',
    f"catalog dispatchDefaults.reviewChannel.provider 应为 codex，实际 {_rc.get('provider')!r}")
chk('codex' in (_rc.get('command') or ''), "catalog reviewChannel.command 未指向 codex exec")
_rce = (d.get('opencodeProviders', {}).get('reviewChannelException') or {}).get('model', '')
chk('github-copilot' not in _rce,
    f"catalog reviewChannelException.model 仍指向已死 copilot：{_rce!r}")
_p2 = d.get('oneshotChannels', {}).get('priority') or []
chk(len(_p2) > 2 and 'codex' in _p2[2],
    f"catalog oneshotChannels.priority[2] 未指向 codex：{_p2[2] if len(_p2) > 2 else None!r}")
_oc = (d.get('whitelist', {}).get('exempt', {}) or {}).get('opencode')
_oc_txt = ' '.join(_oc) if isinstance(_oc, list) else str(_oc)
chk('Copilot' not in _oc_txt or '已死' in _oc_txt or '2026-10-06' in _oc_txt,
    "catalog whitelist.exempt.opencode 仍把 Copilot 写成现行审查通道（异构审 P1-4）")

# ── §3q（2026-10-10）GUI 桥接：每个 GUI_BRIDGE_UPSTREAMS 都必须在 §3.2f 写清「调用 / 切模型 / 切思考 / 查型号」──
#    用户原话：「确保 agent 读完 rift-dispatch 知道怎么调用 JoyCode 和 TRAE，模型切换、切换思考强度」
#    ⇒ 新增桥接渠道却漏写文档 = agent 读完不会用 ⇒ 这里报红。⚠️ 查的是【该渠道小节里】有没有，⛔ 不是全文有没有。
_gb = re.search(r"^GUI_BRIDGE_UPSTREAMS\s*=\s*\{([^}]*)\}", S, re.M)
_gb_ups = sorted(set(re.findall(r"'([a-z0-9._\-]+)'", _gb.group(1)))) if _gb else []
chk(bool(_gb_ups), "SKILL §2 没有 GUI_BRIDGE_UPSTREAMS")
_sec = re.search(r"^### 3\.2f .*?(?=^### |^## )", S, re.S | re.M)
chk(bool(_sec), "SKILL 缺 §3.2f「GUI 桥接通道」一节（agent 读完要知道怎么调用 / 切模型 / 切思考）")
_sec = _sec.group(0) if _sec else ''
for _up in _gb_ups:
    _cli = re.search(rf"'{re.escape(_up)}':\s*'node ([^']+)'", S)
    _script = _cli.group(1).rsplit('/', 1)[-1] if _cli else None
    chk(bool(_script), f"GUI_BRIDGE_CLI 里没有 {_up} 的命令")
    _sub = re.search(rf"^#### [^\n]*{re.escape(_up)}.*?(?=^#### |\Z)", _sec, re.S | re.M)
    chk(bool(_sub), f"§3.2f 缺 {_up} 的小节（标题行 `#### … {_up} …`）")
    if _sub:
        for _need in ([_script] if _script else []) + ['--model', '--thinking', ' models']:
            chk(_need in _sub.group(0), f"§3.2f 的 {_up} 小节没写 `{_need.strip()}`（调用 / 切模型 / 切思考 / 查型号）")

# ── §3r（2026-10-10）本地用户策略：机制在仓库、规则在本机（~/.config/rift-dispatch/policy.local.json，⛔ 不进仓库）──
#    ① §6 收尾的策略兜底必须在（它是「前几道关卡被改坏」时的最后一道，pipeline-test 用变异体证明它能拦）
#    ② 示例文件必须是合法策略，且 allow.upstreams 只写已知 provider（拼错 = 规则静默不生效）
_B2 = re.search(r"## 2\. 决策流程.*?```python\n(.*?)\n```", S, re.S).group(1)
_s6 = _B2.split('# ═══ 6. 统一收尾', 1)
chk(len(_s6) == 2 and re.search(r"^if not policy_allows\(policy_rule, upstream, model\):[^\n]*\n\s+report_policy_blocked_and_stop", _s6[1], re.M),
    "§6 收尾缺本地策略兜底 `if not policy_allows(policy_rule, upstream, model): report_policy_blocked_and_stop(...)`")
chk('policy_rule = match_policy(LOCAL_POLICY, cwd)' in _B2, "§2 没有按 cwd 匹配本地策略（policy_rule = match_policy(LOCAL_POLICY, cwd)）")
import importlib.util as _ilu
_lp_spec = _ilu.spec_from_file_location('local_policy', B / 'scripts' / 'local-policy.py')
_lp = _ilu.module_from_spec(_lp_spec); _lp_spec.loader.exec_module(_lp)
try:
    _ex = _lp.load(str(B / 'policy.local.example.json'))
    chk(_ex is not None, "缺 policy.local.example.json（本地策略格式示例）")
    _known = set(sk) | {k for k in re.findall(r"^  '([a-z0-9._\-]+)':", re.search(r"^WHITELIST = \{.*?^\}", S, re.S | re.M).group(0), re.M)}
    for _r in (_ex or {}).get('rules', []):
        _bad = sorted(set(_r['allow'].get('upstreams', [])) - _known)
        chk(not _bad, f"policy.local.example.json 规则 {_r['id']} 的 allow.upstreams 有未知 provider {_bad}")
except _lp.PolicyError as _err:
    chk(False, f"policy.local.example.json 不是合法策略：{_err}")

# ── §3s（2026-10-11）qoderclicn `-p` 文本模式：现行模板必须换空 cwd + 不写会话文件（§3.2h）──
#    `--tools ""` 只去掉工具 schema，Qoder 仍发 agent 系统提示 + cwd 的 AGENTS.md ⇒ 文本任务约两成脏输出。
#    ⛔ 只按结构取「现行入口」：历史证据字段（creditRecord.source / verifiedByAgent）记录的是当时真跑过的命令，不改也不查；
#       `--acp`（Paseo）走 agent 模式，不在范围。每类入口至少取到 1 条，取不到 = 格式变了检查静默失效 ⇒ 报错（防假绿）。
_QCN_TEXT_FLAGS = ('-w ', '--no-session-persistence')
_qcn_entries = {
    '① SKILL 代码块': [l.strip() for blk in re.findall(r"```[a-z]*\n(.*?)```", S, re.S)
                       for l in blk.splitlines() if l.strip().startswith('qoderclicn -p')],
    '② SKILL §3.2c 降级阶梯': [c for row in S.splitlines() if row.startswith('|') and '`qoderclicn/' in row
                              for c in re.findall(r"`(qoderclicn -p[^`]*)`", row)],
    '③ catalog fallbackLadder': [x['command'] for x in d['dispatchDefaults']['reviewChannel']['fallbackLadder']
                                if x.get('upstream') == 'qoderclicn'],
    '④ catalog freePool.verifyVia': [re.search(r"`(qoderclicn -p[^`]*)`", x.get('verifyVia', '')).group(1)
                                    if re.search(r"`(qoderclicn -p[^`]*)`", x.get('verifyVia', '')) else x.get('verifyVia', '')
                                    for x in d['freePool']['entries'] if x.get('upstream') == 'qoderclicn'],
}
for _where, _cmds in _qcn_entries.items():
    # 🔴 2026-11-19：qfmodel 转付费移出免费池 ⇒ catalog 的 fallbackLadder / freePool 不再含 qoderclicn 条目属正常；
    #    守卫语义改为「有 qoderclicn 条目就必须取到命令」——无条目时跳过（SKILL ①② 的通用模板行仍无条件检查，兜底格式漂移）。
    _has_qcn = {'③ catalog fallbackLadder': any(x.get('upstream') == 'qoderclicn' for x in d['dispatchDefaults']['reviewChannel']['fallbackLadder']),
                '④ catalog freePool.verifyVia': any(x.get('upstream') == 'qoderclicn' for x in d['freePool']['entries'])}.get(_where, True)
    chk(bool(_cmds) or not _has_qcn, f"§3s {_where} 没取到任何 qoderclicn -p 命令（格式变了？检查会静默失效）")
    for _c in _cmds:
        _miss = [f for f in _QCN_TEXT_FLAGS if f not in _c]
        chk(not _miss, f"§3s {_where} 的 `{_c[:70]}…` 缺 {_miss} ⇒ 会把 cwd 的 AGENTS.md 和会话落盘带进文本任务（§3.2h）")
_PM = (B / 'scripts' / 'probe-models.sh').read_text()
_qcn_probe = re.search(r"QCN = \{.*?print\(f?\"FAIL\|超时", _PM, re.S)
chk(bool(_qcn_probe), "§3s 没在 probe-models.sh 里定位到 qcn 探活块（QCN = {… 到 超时分支），检查会静默失效")
if _qcn_probe:
    # ⛔ 只认代码：剥掉 `#` 注释再查（注释里写了参数名会造成假绿 —— 变异测试实测踩过）
    _qcode = "\n".join(l.split('#', 1)[0] for l in _qcn_probe.group(0).splitlines())
    _popen = re.search(r"Popen\(\[(.*?)\]", _qcode, re.S)
    chk(bool(_popen) and "'--no-session-persistence'" in _popen.group(1),
        "§3s probe-models.sh 的 qcn 探活 Popen 参数缺 '--no-session-persistence'（§3.2h）")
    # ⛔ 三者要连成一条链（审查 r1）：X = tempfile.TemporaryDirectory(…) → cwd = X.name → Popen(..., cwd=cwd)
    #    只查「出现过 TemporaryDirectory」会被「建了不用、cwd 换成别的固定目录」骗过
    _td = re.search(r"^\s*(\w+) = tempfile\.TemporaryDirectory\(", _qcode, re.M)
    _cw = _td and re.search(rf"^\s*cwd = {_td.group(1)}\.name\s*$", _qcode, re.M)
    _pc = re.search(r"Popen\(\[.*?\],\s*cwd=(\w+)", _qcode, re.S)
    chk(bool(_td and _cw and _pc and _pc.group(1) == 'cwd'),
        "§3s probe-models.sh 的 qcn 探活必须 X = tempfile.TemporaryDirectory(…) → cwd = X.name → Popen(…, cwd=cwd)（⛔ 不复用 rift-probe / 固定目录）")

print("=== rift-dispatch 一致性校验 ===")
print(f"仓库: {B}")
print("✅ 全部通过" if not e else "\n".join("❌ " + x for x in e))
if w: print("\n".join("⚠️  " + x for x in w))
sys.exit(1 if e else 0)
