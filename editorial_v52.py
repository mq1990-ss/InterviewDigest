"""V5.2 topic-first editorial extension.

Uses the existing V5.1 OpenCode transport and unchanged HTML renderer.
- One episode may contain multiple independent topics.
- Planner -> persisted reviewable topic plan -> focused full-source articles.
- Default ONE article per episode; --topic-ids can explicitly select up to cap.
- Plan is validated by literal anchors from the source, not merely model rankings.
- No publishing; no X threads; no automatic model/provider fallback.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import tempfile
from pathlib import Path

import pipeline as base

TOPIC_ID = re.compile(r"^t\d{2}$")


def normalize_for_match(value: str) -> str:
    # Subtitle cues repeat speaker labels inside otherwise continuous sentences.
    lines = []
    previous_speaker = None
    for line in value.splitlines():
        match = re.match(r'^Speaker (\d+):[ \t]*(.*)$', line)
        if match:
            speaker, words = match.groups()
            lines.append(words if speaker == previous_speaker else line)
            previous_speaker = speaker
        else:
            lines.append(line)
            previous_speaker = None
    value = '\n'.join(lines)
    return re.sub(r"\s+", " ", value.casefold()).strip()


def extract_plan_json(raw: str) -> dict:
    """Recover one schema-compatible JSON object from model text without inventing content.

    Accepts pure JSON, ```json fenced JSON, and a brief preamble/suffix. Strict
    semantic validation remains in parse_plan; malformed or prose-only output fails.
    """
    text = raw.lstrip("\ufeff").strip()
    candidates = [text]
    if '<<<TOPIC_PLAN_JSON>>>' in text:
        block = text.split('<<<TOPIC_PLAN_JSON>>>', 1)[1].split('<<<END_TOPIC_PLAN_JSON>>>', 1)[0]
        candidates.insert(0, block.strip())
    candidates.extend(m.group(1).strip() for m in re.finditer(
        r'```(?:json)?\s*\n(.*?)\n```', text, flags=re.I | re.S))
    decoder = json.JSONDecoder()
    for candidate in candidates:
        try:
            obj = json.loads(candidate)
            if isinstance(obj, dict) and 'topics' in obj:
                return obj
        except json.JSONDecodeError:
            pass
        for match in list(re.finditer(r'\{', candidate))[:200]:
            try:
                obj, _ = decoder.raw_decode(candidate, match.start())
                if isinstance(obj, dict) and 'topics' in obj:
                    return obj
            except json.JSONDecodeError:
                continue
    preview = re.sub(r'\s+', ' ', text[:180])
    raise ValueError('Topic planner output contains no parseable topic-plan JSON object; '
                     f'first characters: {preview!r}')


def parse_plan(raw: str, transcript: str, cfg: dict) -> dict:
    """Read a JSON editorial proposal; fail closed if no real transcript anchoring."""
    plan = extract_plan_json(raw)
    if not isinstance(plan, dict) or not isinstance(plan.get('topics'),list):
        raise ValueError('Topic plan must be a JSON object containing topics[]')
    if plan.get('episode_kind') not in ('single_episode','multi_episode','unknown'):
        raise ValueError('Topic planner must classify episode_kind')
    if len(plan['topics']) not in range(1,7):
        raise ValueError('Topic planner must return 1-6 candidate topics')
    seen=set()
    normalized_transcript=normalize_for_match(transcript)
    clean=[]
    for t in plan['topics']:
        if not isinstance(t,dict):
            raise ValueError('Topic entries must be objects')
        tid=t.get('id','')
        if not isinstance(tid,str) or not TOPIC_ID.fullmatch(tid) or tid in seen:
            raise ValueError('Topic IDs must be unique t01, t02, ...')
        seen.add(tid)
        title=t.get('title','')
        if not isinstance(title,str) or not (8<=len(title)<=100):
            raise ValueError(f'{tid}: title must contain 8-100 characters')
        for field in ('central_question','editorial_angle'):
            if not isinstance(t.get(field),str) or len(t[field].strip())<10:
                raise ValueError(f'{tid}: missing {field}')
        anchors=t.get('anchor_phrases',[])
        if not isinstance(anchors,list) or not (2<=len(anchors)<=5) or not all(isinstance(a,str) for a in anchors):
            raise ValueError(f'{tid}: supply 2-5 literal English source anchors')
        found=[a for a in anchors if 15<=len(a)<=200 and normalize_for_match(a) in normalized_transcript]
        if len(found)<int(cfg.get('topic_min_anchors',1)):
            raise ValueError(f'{tid}: no sufficient exact source anchors; regenerate plan instead of inventing source evidence')
        for score_name in ('depth_score','coherence_score','confidence_score'):
            v=t.get(score_name)
            if isinstance(v,bool) or not isinstance(v,(int,float)) or not 1<=v<=5:
                raise ValueError(f'{tid}: {score_name} must be 1-5')
        t={**t,
           'anchor_matches':found,
           'anchor_validation':f'{len(found)}/{len(anchors)}',
           'editorial_score':round(.45*t['depth_score'] + .35*t['coherence_score'] + .20*t['confidence_score'],2)}
        clean.append(t)
    recommended=plan.get('recommended_ids')
    if not isinstance(recommended,list) or not all(isinstance(x,str) and x in seen for x in recommended):
        raise ValueError('recommended_ids must refer to existing topics')
    plan['topics']=clean
    return plan


def planner_prompt() -> str:
    return (
        '你是专业中文财经科技访谈主编。附件是一整期英文访谈原文，不是多篇文章。只做独立选题规划，不写公众号正文。'
        '按完整对话识别1—6个可独立成文的主题，不强行合并不相关话题，也不要为了凑数量拆碎同一论证。'
        '每个主题的editorial_angle需要明确核心张力、论点及双方主要分歧；central_question提出读者关心的真实问题。'
        '若基础设施与IPO的经济逻辑紧密相关，可合并为一篇；预测市场与民调通常是另一独立主题。'
        '评分分别按深度（论证细节是否足够）、连贯（主题是否完整）、原文可确认度（是否有确切依据）给1—5分，'
        '保守打分；对严重依赖转录疑点的选题给较低confidence_score，并在editorial_risks列明。'
        '每个主题anchor_phrases给2—5段原文【逐字复制】的短英文句段，每段约6—18个英文单词；'
        '锚点必须出现在附件中，不能改写、补词，不要超过200个字符。至少覆盖两处不同论证位置。'
        '推荐recommended_ids按主题独立性和内容价值排序，通常一集推荐1—2个，不能一概全选。'
        '不用外部搜索，不要假设转录中的选举结果、估值、姓名等已经核实。'
        '只返回可直接解析的JSON，不加Markdown围栏。严格使用以下结构：'
        '{"episode_kind":"single_episode","episode_title":"节目标题",'
        '"topics":[{"id":"t01","title":"有锋芒的中文题目","central_question":"核心问句",'
        '"editorial_angle":"本篇要沿哪一条推理线展开，谁不同意谁以及为何",'
        '"anchor_phrases":["原文逐字短片段1","原文逐字短片段2"],'
        '"depth_score":4,"coherence_score":4,"confidence_score":4,'
        '"editorial_risks":["待核实的原始转录问题"]}],"recommended_ids":["t01"]}'
    )


def article_prompt(topic: dict, episode_title: str) -> str:
    style = base.STYLE_GUIDE.read_text(encoding='utf-8') if base.STYLE_GUIDE.exists() else ''
    style = style[:14000]
    angle = topic['editorial_angle']
    return (
        '你是财经、科技领域的中文深度编译编辑。附件包含【完整英文访谈原文】和【已经从原文核查过锚点的本篇选题卡】。'
        '最重要的是写出一篇聚焦单一议题的高密度访谈精读笔记，而不是按整期节目顺序写流水账。\n'
        f'本篇选题：{topic["title"]}。核心问题：{topic["central_question"]}。论述角度：{angle}。\n'
        f'节目原标题：{episode_title}。\n'
        '只取与本主题有关的对话；其他话题若无直接逻辑关系不要包含。\n'
        '结构要求：\n'
        '1. 【# 标题】：受访者 / 节目名 + 本选题最核心的问题或判断。\n'
        '2. 【## 受访者介绍】（100—180字）：写清他是谁、当下所处位置与独特视角；允许为知名嘉宾/机构补充 1—2 句公开客观履历，并把补充内容写入 EDITOR_CHECK_MD。\n'
        '3. 【## 核心精炼】（400—700字）：1—2 句总领本选题核心张力 + 3—5 条加粗结论要点。\n'
        '4. 【## 议题标题】（2—5 个二级标题）：节内采用原味 Q&A 对话体（`**主持人**：...`、`**受访者**：第一人称回答`），保留完整推理、论据、反驳与交锋；'
        '长回答拆成 80—150 字短段，核心判断句加粗；每 1—2 节自然穿插 1 个 Markdown `>` 金句高亮框（不要加「观点摘录（编者意译）：」标签）。\n'
        '5. 【## 结语】与【## 来源与说明】：简短收束留白，末尾固定 4 行来源元数据与编译说明。\n'
        '严禁在 WECHAT_MD 正文中写「未独立核实」「更适合作为受访者描述」「访谈未展开」「止于方向性描述」「待核实」等审稿免责句，也不要反复写「笔记称」「据称」；'
        '所有转录疑点、补充履历、数字口径与版权核查统一放入 EDITOR_CHECK_MD。\n'
        '不得进行网络请求或读写本地文件，附件才是事实来源。\n'
        '\n【版式规范，非事实来源】\n' + style + '\n【结束版式规范】\n'
        '严格以以下标记返回，不使用代码围栏或多余文字：\n'
        '<<<WECHAT_MD>>>\n# 具体中文标题\n\n## 受访者介绍\n\n100—180字嘉宾与视角介绍\n\n'
        '## 核心精炼\n\n总领句与 3—5 条高密度要点。\n\n'
        '## 议题一：有观点的二级标题\n\n**主持人**：...\n\n**受访者**：...\n\n> 锐利金句或核心洞见\n\n'
        '## 议题二：后续对谈\n\n...\n\n## 结语\n\n...\n\n## 来源与说明\n\n'
        '节目：...\n\n原标题：...\n\n来源链接：...\n\n说明：根据公开英文访谈编译整理，部分背景信息与译法请以原始节目为准。\n'
        '<<<END_WECHAT_MD>>>\n'
        '<<<EDITOR_CHECK_MD>>>\n## 编辑复核（仅供内部，不是文章）\n'
        '- 补充履历核对：列出原文之外补充的嘉宾/机构客观背景；\n'
        '- 待核实的人物、数字和日期；引用可核对的原文英文检索短语；\n'
        '- 观点归属、原文背景以及版权使用须人工核查。\n<<<END_EDITOR_CHECK_MD>>>'
    )


def _save_raw(item_id: str, label: str, text: str) -> Path:
    d=base.OUTPUT / '_needs_attention'
    d.mkdir(parents=True,exist_ok=True)
    path=d/f'{item_id}_{label}_raw_response.txt'
    path.write_text(text,encoding='utf-8')
    return path


def get_plan(item: dict, cfg: dict, transcript: str, temp: Path) -> dict:
    """Cache by episode/source content, model and schema to avoid duplicate model cost."""
    folder=base.OUTPUT/'_topic_plans'/item['id']
    cache=folder/'topic_plan.json'
    sha=hashlib.sha256(transcript.encode('utf-8')).hexdigest()
    cached=base.load_json(cache,{})
    if (not cfg.get('_force') and cached.get('_source_sha256')==sha and cached.get('_model')==cfg['model']
         and cached.get('_schema_version')=='5.2'):
        base.log(f'CACHED TOPIC PLAN: {cache} (no model call)')
        return cached
    fp=temp/'topic_source.txt'
    fp.write_text(base.source_header(item)+'\n【完整英文访谈原文】\n'+transcript,encoding='utf-8')
    raw=base.opencode_run(fp,planner_prompt(),cfg['model'],'topic-plan')
    try:
        plan=parse_plan(raw,transcript,cfg)
    except ValueError:
        saved=_save_raw(item['id'],'topic_plan',raw)
        base.log(f'TOPIC PLAN needs attention; raw saved: {saved}')
        raise
    plan.update({'_source_sha256':sha,'_model':cfg['model'],'_schema_version':'5.2',
                 '_source_title':item['title'],'_source_url':item.get('url',''),
                 '_created_at':dt.datetime.now(dt.timezone.utc).isoformat(),
                 '_status':'suggestions_pending_human_editorial_review'})
    folder.mkdir(parents=True,exist_ok=True)
    base.save_json(cache,plan)
    (folder/'topic_plan.md').write_text(plan_markdown(plan),encoding='utf-8')
    base.log(f'TOPIC PLAN saved: {cache}')
    return plan



def recover_saved_topic_plan(item: dict, cfg: dict) -> Path:
    """Validate and cache the saved model response; never make another model request."""
    base.OUTPUT.mkdir(parents=True, exist_ok=True)
    raw_file = base.OUTPUT / '_needs_attention' / f'{item["id"]}_topic_plan_raw_response.txt'
    if not raw_file.is_file():
        raise FileNotFoundError(f'No saved topic-plan response: {raw_file}')
    transcript = _load_complete(item, cfg)
    raw = raw_file.read_text(encoding='utf-8-sig')
    plan = parse_plan(raw, transcript, cfg)
    folder = base.OUTPUT / '_topic_plans' / item['id']
    folder.mkdir(parents=True, exist_ok=True)
    plan.update({'_source_sha256': hashlib.sha256(transcript.encode('utf-8')).hexdigest(),
                 '_model': cfg['model'], '_schema_version': '5.2',
                 '_source_title': item['title'], '_source_url': item.get('url', ''),
                 '_created_at': dt.datetime.now(dt.timezone.utc).isoformat(),
                 '_status': 'suggestions_pending_human_editorial_review',
                 '_recovered_from': str(raw_file)})
    base.save_json(folder / 'topic_plan.json', plan)
    preview = folder / 'topic_plan.md'
    preview.write_text(plan_markdown(plan), encoding='utf-8')
    base.log(f'RECOVERED TOPIC PLAN (no model call): {preview}')
    return preview


def plan_markdown(plan: dict) -> str:
    lines=['# 访谈选题规划（待审核）','',f'节目：{plan.get("_source_title",plan.get("episode_title","未知"))}','',
           '评分是模型的编辑建议，不是外部事实核查；锚点已对照输入文字稿做字符串匹配。','']
    for t in plan.get('topics',[]):
        lines.extend([f'## {t["id"]} | {t["title"]}',
                      f'评分：{t["editorial_score"]:.2f}/5；原文锚点：{t["anchor_validation"]}',
                      f'核心问题：{t["central_question"]}',f'论述方向：{t["editorial_angle"]}',
                      '原文锚点：'] + [f'- {x}' for x in t['anchor_matches']]
                     + ['需要核实：'] + [f'- {x}' for x in t.get('editorial_risks',[])] + [''])
    lines += ['模型建议优先：'+', '.join(plan.get('recommended_ids',[])),
              '只做选题预览：py -3 .\\pipeline.py --plan-only',
              '指定题目成文：py -3 .\\pipeline.py --topic-ids t01',
              '不会自动发布公众号。']
    return '\n'.join(lines)+'\n'


def choose_topics(plan: dict, cfg: dict) -> list[dict]:
    lookup={t['id']:t for t in plan['topics']}
    manual=cfg.get('_cli_topic_ids',[])
    if plan.get('episode_kind') != 'single_episode' and not manual:
        raise ValueError('Source may contain multiple episodes or episode boundary is uncertain; inspect topic_plan.md and explicitly choose a topic')
    max_count=int(cfg.get('max_topics_per_episode',1))
    if max_count<1 or max_count>3:
        raise ValueError('max_topics_per_episode must be between 1 and 3')
    if manual:
        if len(manual)>max_count or len(set(manual))!=len(manual) or any(x not in lookup for x in manual):
            raise ValueError(f'--topic-ids must choose up to {max_count} distinct IDs from plan')
        return [lookup[x] for x in manual]
    score_min=float(cfg.get('topic_min_score',3.6))
    priority={tid:i for i,tid in enumerate(plan['recommended_ids'])}
    topics=sorted(plan['topics'], key=lambda t:(t['id'] not in priority,
                          priority.get(t['id'],99),-t['editorial_score']))
    return [t for t in topics if t['editorial_score']>=score_min][:max_count]


def guard_article(parts: dict[str, str], cfg: dict):
    """Reject incomplete or malformed drafts before adding to normal draft queue."""
    article = parts['wechat']
    minchars = int(cfg.get('min_article_chinese_chars', 900))
    if len(re.findall(r'[\u4e00-\u9fff]', article)) < minchars:
        raise ValueError('Focused draft is too short for a deep-dive; saved for editorial inspection')

    if ('EDITOR_CHECK_MD' in article or
            re.search(r'(?m)^#{1,4}\s*(?:编辑复核|内部检查|事实核查清单)', article)):
        raise ValueError('Editorial checklist leaked into article')

    if not re.search(r'(?m)^## 来源与说明\s*$', article):
        raise ValueError('Focused draft missing source and adaptation note')

    profile_match = re.search(r'(?m)^## 受访者介绍\s*$', article)
    if profile_match:
        after_profile = article[profile_match.end():]
        next_h2 = re.search(r'(?m)^##\s+', after_profile)
        profile_body = (after_profile[:next_h2.start()] if next_h2 else after_profile).strip()
        profile_paras = [p.strip() for p in re.split(r'\n\s*\n', profile_body) if p.strip()]
        profile_zh = len(re.findall(r'[\u4e00-\u9fff]', profile_body))
        if not profile_paras or len(profile_paras) > 3 or profile_zh > 700:
            raise ValueError(
                f'Profile section malformed ({len(profile_paras)} paragraphs, {profile_zh} Chinese chars); '
                'check heading separation after 受访者介绍'
            )

        summary_match = re.search(r'(?m)^## 核心精炼\s*$', article)
        if not summary_match:
            raise ValueError('V6 draft missing 核心精炼 section')
        after_summary = article[summary_match.end():]
        next_h2_after_sum = re.search(r'(?m)^##\s+', after_summary)
        summary_body = (after_summary[:next_h2_after_sum.start()] if next_h2_after_sum else after_summary).strip()
        summary_zh = len(re.findall(r'[\u4e00-\u9fff]', summary_body))
        if not summary_body or summary_zh > 2500:
            raise ValueError(
                f'Summary section malformed ({summary_zh} Chinese chars); '
                'check heading separation after 核心精炼'
            )

        dialogue_sections = re.findall(r'(?m)^## (?!受访者介绍|核心精炼|编者按|来源与说明|结语)', article)
        if len(dialogue_sections) < 2:
            raise ValueError('Focused draft has too few argumentative sections')
        return

    # Backward compatibility for historical V5 drafts using ## 编者按.
    intro_match = re.search(r'(?m)^## 编者按\s*$', article)
    if not intro_match:
        raise ValueError('Focused draft missing editor intro')
    after_intro = article[intro_match.end():]
    next_h2 = re.search(r'(?m)^##\s+', after_intro)
    intro_body = (after_intro[:next_h2.start()] if next_h2 else after_intro).strip()
    intro_paras = [p.strip() for p in re.split(r'\n\s*\n', intro_body) if p.strip()]
    intro_zh = len(re.findall(r'[\u4e00-\u9fff]', intro_body))
    if not intro_paras or len(intro_paras) > 2 or intro_zh > 600:
        raise ValueError(
            f'Editor intro malformed ({len(intro_paras)} paragraphs, {intro_zh} Chinese chars); '
            'likely missing first section heading'
        )
    if len(re.findall(r'(?m)^## (?!编者按|来源与说明|结语)', article)) < 2:
        raise ValueError('Focused draft has too few argumentative sections')
    if '观点摘录（编者意译）' not in article:
        raise ValueError('Focused draft missing a marked takeaway quote')


def ensure_source_note(parts: dict[str, str], item: dict) -> dict[str, str]:
    """Repair only missing source-note formatting using verified local metadata.

    Never infer a URL or attribution from the language model output. Missing
    provenance is explicitly flagged for human review.
    """
    article = parts['wechat'].rstrip()
    if re.search(r'(?m)^## 来源与说明\s*$', article):
        return parts
    # Accept another recognisable source-note section heading as equivalent.
    variant = re.search(
        r'(?m)^#{2,3}\s*(?:原文来源|资料来源|原始来源|节目来源|来源及说明|来源说明|原文与说明|参考来源|来源)\s*(?::|：)?\s*$',
        article,
    )
    if variant:
        parts['wechat'] = article[:variant.start()] + '## 来源与说明' + article[variant.end():] + '\n'
        return parts
    title = str(item.get('title') or '未标明标题的英文访谈').replace('\n', ' ').strip()
    url = str(item.get('url') or '').strip()
    source_name = str(item.get('name') or '英文访谈').strip()
    url_line = f'来源链接：{url}' if re.match(r'^https?://', url, flags=re.I) else '来源链接：待人工补充核验'
    note = (
        f'节目：{source_name}\n\n'
        f'原标题：{title}\n\n'
        f'{url_line}\n\n'
        '说明：根据公开英文访谈编译整理，部分背景信息与译法请以原始节目为准。'
    )
    parts['wechat'] = article + '\n\n## 来源与说明\n\n' + note + '\n'
    parts['qc'] = (parts.get('qc', '').rstrip() +
                   '\n\n- 程序根据输入来源元数据补充了「来源与说明」，'
                   '请在发布前核对节目原标题、嘉宾身份与原始链接。\n').lstrip()
    return parts


def recover_focused_topic(cfg: dict, topic_id: str, episode_id: str = '') -> int:
    """Promote an already-saved focused raw draft, without invoking any model.

    Still requires a valid cached topic plan and all deep-article quality gates.
    Outputs remain drafts requiring human fact and copyright review.
    """
    if not TOPIC_ID.fullmatch(topic_id):
        raise ValueError('Use a topic ID like t01')
    attention = base.OUTPUT / '_needs_attention'
    files = sorted(attention.glob(f'*_{topic_id}_raw_response.txt'),
                   key=lambda f: f.stat().st_mtime, reverse=True) if attention.exists() else []
    if episode_id:
        files = [f for f in files if f.name == f'{episode_id}_{topic_id}_raw_response.txt']
    if not files:
        base.log(f'No saved raw focused draft for {topic_id} in {attention}')
        return 1
    failures = 0
    recovered = 0
    for file in files:
        iid = file.name.removesuffix(f'_{topic_id}_raw_response.txt')
        plan_path = base.OUTPUT / '_topic_plans' / iid / 'topic_plan.json'
        plan = base.load_json(plan_path, {})
        topic = next((t for t in plan.get('topics', []) if t.get('id') == topic_id), None)
        if not topic:
            failures += 1
            base.log(f'RECOVERY SKIPPED: valid cached topic {topic_id} not found: {plan_path}')
            continue
        item = {'id': iid, 'name': 'manual_inbox',
                'title': plan.get('_source_title') or plan.get('episode_title') or '英文访谈',
                'url': plan.get('_source_url', ''), 'published': '', 'type': 'recovered_topic'}
        try:
            parts = base.parse_outputs(file.read_text(encoding='utf-8-sig'))
            ensure_source_note(parts, item)
            guard_article(parts, cfg)
            child = {**item, 'id': f'{iid}/{topic_id}',
                     'title': topic.get('title', item['title']),
                     'episode_id': iid, 'topic_id': topic_id}
            out = base.save_article_outputs(child, cfg, parts, source_meta={
                'original_episode_id': iid, 'original_episode_title': item['title'],
                'topic_id': topic_id, 'topic_title': topic.get('title', ''),
                'source_processing_mode': 'topic_first_saved_response_recovery',
                'recovered_from_raw_response': str(file),
                'source_note_auto_repaired': True,
                'status': 'requires_human_review_not_published',
            })
            recovered += 1
            base.log(f'RECOVERED FOCUSED [{topic_id}] (no model call): {out}')
        except (ValueError, KeyError, OSError) as exc:
            failures += 1
            base.log(f'RECOVERY REQUIRES REVIEW: {file}: {type(exc).__name__}: {exc}')
    base.log(f'Focused recovery: {recovered} restored, {failures} not restored; zero model calls')
    return 1 if failures or not recovered else 0


def _load_complete(item:dict,cfg:dict)->str:
    text=base.get_text(item)
    if len(text.strip())<cfg['min_source_chars']:
        raise ValueError(f'Source too short: {len(text)} chars')
    limit=int(cfg.get('max_direct_chars', 400000))
    if len(text)>limit:
        raise ValueError(f'Topic-first full-source mode requires <= {limit} characters, got {len(text)}; '
                         'split into separate source episodes only with verified boundaries; not quietly summarize')
    return text


def plan_topics_only(item:dict,cfg:dict)->Path:
    base.OUTPUT.mkdir(parents=True,exist_ok=True)
    base.WORK.mkdir(parents=True,exist_ok=True)
    text=_load_complete(item,cfg)
    with tempfile.TemporaryDirectory(prefix='topic_',dir=base.WORK) as td:
        plan=get_plan(item,cfg,text,Path(td))
    choices=choose_topics(plan,cfg)
    for topic in plan['topics']:
        base.log(f"TOPIC [{topic['id']}] score={topic['editorial_score']} anchors={topic['anchor_validation']} {topic['title']}")
    base.log('AUTO SELECTION: '+(', '.join(x['id'] for x in choices) or 'none (manual review required)'))
    return base.OUTPUT/'_topic_plans'/item['id']/'topic_plan.md'


_TAKEAWAY_SIGNALS = (
    '认为', '指出', '核心', '关键', '本质', '归根结底', '意味着',
    '警示', '问题在于', '真正', '矛盾', '风险', '前提', '反驳', '分歧',
)


def normalize_full_takeaway(parts: dict[str, str]) -> None:
    """Format an existing substantive body paragraph as a takeaway without inventing text."""
    article = parts['wechat']
    if '观点摘录（编者意译）' in article:
        return
    section = ''
    candidates = []
    for match in re.finditer(r'(?m)^## ([^\n]+)\n|(?<=\n\n)([^\n#>][^\n]+)(?=\n\n|\Z)', article):
        if match.group(1):
            section = match.group(1).strip()
            continue
        paragraph = match.group(2)
        if (section and section not in ('编者按', '来源与说明', '结语') and
                60 <= len(paragraph) <= 350 and paragraph.endswith(('。', '！', '？')) and
                not paragraph.startswith(('-', '*', '|', '```'))):
            score = sum(1 for kw in _TAKEAWAY_SIGNALS if kw in paragraph)
            candidates.append((score, -len(candidates), match))
    if not candidates:
        return
    _, _, best = max(candidates, key=lambda item: (item[0], item[1]))
    paragraph = best.group(2)
    parts['wechat'] = article[:best.start()] + '> 观点摘录（编者意译）：' + paragraph + article[best.end():]
    parts['qc'] = parts.get('qc', '').rstrip() + '\n\n- 排版程序将已有正文段落转为观点摘录框，未增加或改写文字；请结合原文核对发言归属。\n'


def split_dialogue_parts(text: str, part_chars: int = 55000, max_parts: int = 12) -> list[str]:
    """Split a long transcript along paragraph boundaries without dropping any text."""
    if part_chars < 1000:
        raise ValueError('part_chars must be >= 1000')
    parts: list[str] = []
    current = ''
    for para in re.split(r'\n\s*\n', text):
        if not para.strip():
            continue
        pieces = [para] if len(para) <= part_chars else [
            para[i:i + part_chars] for i in range(0, len(para), part_chars)
        ]
        for piece in pieces:
            if current and len(current) + len(piece) + 2 > part_chars:
                parts.append(current)
                current = ''
            current = f'{current}\n\n{piece}' if current else piece
    if current:
        parts.append(current)
    if not parts:
        raise ValueError('Transcript contains no readable paragraphs')
    if len(parts) > max_parts:
        raise ValueError(
            f'Transcript requires {len(parts)} dialogue parts (max {max_parts}); '
            'increase full_dialogue_part_chars or split source cleanly'
        )
    return parts


def full_episode_single_prompt() -> str:
    return base.final_prompt() + (
        '\n【整场访谈单次全量生成补充要求】：\n'
        '本次任务必须覆盖整场访谈从开头到结尾的全部实质议题、案例、数据与交锋，按原文对话推进顺序分为 4—8 个 `## ` 议题章节；'
        '若原文带有目录或时间戳，必须逐项覆盖包括后半段与结尾，绝不半途压缩或遗漏。\n'
        '对话正文不受旧版字数上限限制，以近完整还原有价值的问答为第一原则。\n'
        '再次确认：绝对不在正文中写审稿免责句（如「未独立核实」「止于方向性描述」），所有复核项放入 <<<EDITOR_CHECK_MD>>>。'
    )


def full_front_prompt() -> str:
    style = base.STYLE_GUIDE.read_text(encoding='utf-8').strip() if base.STYLE_GUIDE.exists() else ''
    style_block = ('\n【风格与排版指导：仅提供写作方式，绝不是事实来源】\n' + style[:10000] + '\n【结束】\n') if style else ''
    return (
        '你是财经、科技领域的中文深度编译编辑。附件是一篇超长英文访谈的完整原文。\n'
        '由于对话实录将在后续分段生成并拼接到本文中，本步骤【只输出文章头部与尾注框架】，不要输出逐节 Q&A 对话章节，确保输出简洁精准、不截断。\n'
        '必须包含以下五个独立二级结构：\n'
        '1. `# 标题`：受访者 / 节目名 + 最锋利的核心命题或问句。\n'
        '2. `## 受访者介绍`（100—180字）：写清他是谁、当下所处位置与独特视角；允许为知名嘉宾/机构补充 1—2 句公开客观履历，并逐条记入 EDITOR_CHECK_MD。\n'
        '3. `## 核心精炼`（600—1000字）：1—2 句总领整场访谈主线与核心矛盾 + 4—6 条高密度要点（`- **加粗核心判断**：2—3 句关键论据、数字或分歧`），必须涵盖访谈后半段重要结论。\n'
        '4. `## 结语`（1—2段）：简短收束留下的关键变量或悬念。\n'
        '5. `## 来源与说明`：固定 4 行（节目、原标题、原始链接、编译整理说明）。\n'
        '严禁在 WECHAT_MD 中写审稿免责句，不要调用工具。\n'
        + style_block +
        '严格按以下两个分隔标记返回：\n'
        '<<<WECHAT_MD>>>\n# 中文标题\n\n## 受访者介绍\n\n...\n\n## 核心精炼\n\n...\n\n## 结语\n\n...\n\n## 来源与说明\n\n'
        '节目：...\n\n原标题：...\n\n来源链接：...\n\n说明：根据公开英文访谈编译整理，部分背景信息与译法请以原始节目为准。\n'
        '<<<END_WECHAT_MD>>>\n'
        '<<<EDITOR_CHECK_MD>>>\n## 编辑复核（仅供内部，不是文章）\n'
        '- 补充履历核对与整期重点转录疑点。\n'
        '<<<END_EDITOR_CHECK_MD>>>'
    )


def full_dialogue_part_prompt(part_idx: int, total_parts: int, article_title: str) -> str:
    return (
        f'你是财经、科技领域的中文深度编译编辑。你正在撰写《{article_title}》的「完整对话实录」第 {part_idx}/{total_parts} 部分。\n'
        '附件中【上一段结尾上下文（仅供衔接，请勿重复翻译）】仅帮你衔接语境，绝对不要翻译那部分；'
        '请只针对【本段英文访谈正文】输出近完整的中文精编 Q&A 对话章节。\n'
        '写作规则：\n'
        '1. 用 2—4 个有观点的 `## 议题标题` 组织本段对话（不要输出 `# H1`、`## 受访者介绍`、`## 核心精炼`、`## 结语`、`## 来源与说明`）。\n'
        '2. 节内采用原味 Q&A 对话体：`**主持人（或具体人名）**：提问/追问`、`**受访者（具体人名）**：第一人称回答`。\n'
        '3. 只删口播广告与纯口癖，保留所有实质提问、完整推理链、具体案例、数字与反驳；长回答拆为 80—150 字短段，核心判断句加粗。\n'
        '4. 每 1—2 个议题自然穿插 1 个 Markdown `>` 金句高亮框（不要写「观点摘录（编者意译）：」前缀）。\n'
        '5. 严禁在对话正文中写「未独立核实」「访谈未展开」「止于方向性描述」等审稿免责句；可疑人名、数字、日期写入 EDITOR_CHECK_MD。\n'
        '严格按以下两个分隔标记返回：\n'
        '<<<DIALOGUE_MD>>>\n## 议题标题\n\n**主持人**：...\n\n**受访者**：...\n<<<END_DIALOGUE_MD>>>\n'
        '<<<EDITOR_CHECK_MD>>>\n'
        f'- 第 {part_idx}/{total_parts} 段待核实人物、数字与英文检索短语。\n'
        '<<<END_EDITOR_CHECK_MD>>>'
    )


def parse_dialogue_part(raw: str) -> tuple[str, str]:
    """Extract and sanitize one dialogue chunk returned by multipart generation."""
    text = raw.lstrip('\ufeff').strip()
    qc = ''
    qc_match = re.search(
        r'<<<EDITOR_CHECK_MD>>>\s*(.*?)\s*<<<END_EDITOR_CHECK_MD>>>',
        text,
        flags=re.DOTALL,
    )
    if qc_match:
        qc = qc_match.group(1).strip()

    body = ''
    dlg_match = re.search(r'<<<DIALOGUE_MD>>>\s*(.*?)\s*<<<END_DIALOGUE_MD>>>', text, flags=re.DOTALL)
    if dlg_match:
        body = base._clean_model_markdown(dlg_match.group(1))
    else:
        for start_tag, end_tag in (('<<<DIALOGUE_MD>>>', '<<<EDITOR_CHECK_MD>>>'),
                                   ('<<<WECHAT_MD>>>', '<<<END_WECHAT_MD>>>')):
            if start_tag in text:
                cand = text.split(start_tag, 1)[1]
                for stop in (end_tag, '<<<END_DIALOGUE_MD>>>', '<<<EDITOR_CHECK_MD>>>'):
                    if stop in cand:
                        cand = cand.split(stop, 1)[0]
                body = base._clean_model_markdown(cand)
                break
        if not body:
            cand = text.split('<<<EDITOR_CHECK_MD>>>', 1)[0]
            h2 = re.search(r'(?m)^##\s+\S', cand)
            if h2:
                cand = cand[h2.start():]
            body = base._clean_model_markdown(cand)

    body, extra_qc = base.separate_editorial_appendix(body)
    if extra_qc:
        qc = (qc + '\n\n' + extra_qc).strip()

    # Strip accidental H1 or reserved framing headings if the model emitted them.
    body = re.sub(r'(?m)^#\s+[^\n]+\n*', '', body).strip()
    reserved = {'受访者介绍', '核心精炼', '编者按', '结语', '来源与说明'}
    filtered_chunks: list[str] = []
    matches = list(re.finditer(r'(?m)^##\s+([^\n]+)$', body))
    if matches:
        for idx, m in enumerate(matches):
            heading = m.group(1).strip()
            end = matches[idx + 1].start() if idx + 1 < len(matches) else len(body)
            if heading in reserved:
                continue
            filtered_chunks.append(body[m.start():end].strip())
        body = '\n\n'.join(c for c in filtered_chunks if c).strip()

    if len(re.findall(r'[\u4e00-\u9fff]', body)) < 150 or not re.search(r'(?m)^##\s+\S', body):
        raise ValueError('Multipart dialogue chunk missing substantive Chinese Q&A sections')
    return body, qc


def assemble_multipart_article(front_md: str, dialogue_parts: list[str]) -> str:
    """Insert generated dialogue sections before ## 结语 or ## 来源与说明."""
    joined_dialogue = '\n\n'.join(p.strip() for p in dialogue_parts if p.strip()).strip()
    if not joined_dialogue:
        raise ValueError('No dialogue sections available to assemble')
    front = front_md.strip()
    anchor = re.search(r'(?m)^##\s*(?:结语|来源与说明)\s*$', front)
    if anchor:
        head = front[:anchor.start()].rstrip()
        tail = front[anchor.start():].lstrip()
        return f'{head}\n\n{joined_dialogue}\n\n{tail}\n'
    return f'{front}\n\n{joined_dialogue}\n'


def _extract_h1_title(markdown_text: str, fallback: str) -> str:
    m = re.search(r'(?m)^#\s+([^\n]+)$', markdown_text)
    return m.group(1).strip() if m else fallback


def process_full_episode(item: dict, cfg: dict) -> Path:
    existing = sorted(base.OUTPUT.glob(f'*/{item["id"]}/full/wechat.html'))
    if not cfg.get('_force') and existing and (existing[-1].parent / 'wechat.md').is_file():
        base.log('EXISTING FULL DRAFT (no model call)')
        return existing[-1].parent
    text = _load_complete(item, cfg)
    base.WORK.mkdir(parents=True, exist_ok=True)
    single_limit = int(cfg.get('full_single_pass_max_chars', 80000))
    part_chars = int(cfg.get('full_dialogue_part_chars', 55000))

    with tempfile.TemporaryDirectory(prefix='full_', dir=base.WORK) as td:
        td_path = Path(td)
        if len(text) <= single_limit:
            source = td_path / 'full_transcript.txt'
            source.write_text(base.source_header(item) + '\n【完整英文访谈原文】\n' + text, encoding='utf-8')
            raw = base.opencode_run(source, full_episode_single_prompt(), cfg['model'], 'write-full')
            try:
                sections = base.parse_outputs(raw)
                ensure_source_note(sections, {**item, 'generation_scope': 'full_episode'})
                guard_article(sections, cfg)
            except ValueError:
                _save_raw(item['id'], 'full', raw)
                raise
            source_meta = {
                'original_episode_id': item['id'],
                'original_episode_title': item['title'],
                'source_processing_mode': 'full_episode_v6_single_pass',
                'source_characters': len(text),
                'complete_original_provided_to_writer': True,
                'status': 'requires_human_review_not_published',
            }
        else:
            parts_text = split_dialogue_parts(text, part_chars)
            base.log(f'FULL EPISODE multipart mode: {len(text)} chars -> {len(parts_text)} dialogue parts')
            front_src = td_path / 'full_front_transcript.txt'
            front_src.write_text(base.source_header(item) + '\n【完整英文访谈原文】\n' + text, encoding='utf-8')
            raw_front = base.opencode_run(front_src, full_front_prompt(), cfg['model'], 'write-full-front')
            try:
                front_sections = base.parse_outputs(raw_front)
            except ValueError:
                _save_raw(item['id'], 'full_front', raw_front)
                raise

            article_title = _extract_h1_title(front_sections['wechat'], item['title'])
            dialogue_mds: list[str] = []
            qc_blocks: list[str] = [front_sections.get('qc', '').strip()]
            total_parts = len(parts_text)
            for idx, chunk_text in enumerate(parts_text, 1):
                context_tail = parts_text[idx - 2][-600:].strip() if idx > 1 else ''
                part_file = td_path / f'full_part_{idx:02d}.txt'
                payload = base.source_header(item)
                if context_tail:
                    payload += f'\n【上一段结尾上下文（仅供衔接，请勿重复翻译）】\n{context_tail}\n'
                payload += f'\n【本段英文访谈正文（第 {idx}/{total_parts} 段）】\n{chunk_text}\n'
                part_file.write_text(payload, encoding='utf-8')
                raw_part = base.opencode_run(
                    part_file,
                    full_dialogue_part_prompt(idx, total_parts, article_title),
                    cfg['model'],
                    f'write-full-part-{idx:02d}',
                )
                try:
                    part_md, part_qc = parse_dialogue_part(raw_part)
                except ValueError:
                    _save_raw(item['id'], f'full_part_{idx:02d}', raw_part)
                    raise
                dialogue_mds.append(part_md)
                if part_qc:
                    qc_blocks.append(part_qc)

            assembled = assemble_multipart_article(front_sections['wechat'], dialogue_mds)
            clean_wechat, extra_qc = base.normalize_article_structure(assembled)
            if extra_qc:
                qc_blocks.append(extra_qc.strip())
            sections = {
                'wechat': clean_wechat,
                'qc': '\n\n'.join(b for b in qc_blocks if b).strip() + '\n',
            }
            try:
                ensure_source_note(sections, {**item, 'generation_scope': 'full_episode'})
                guard_article(sections, cfg)
            except ValueError:
                _save_raw(item['id'], 'full_assembled', sections['wechat'])
                raise
            source_meta = {
                'original_episode_id': item['id'],
                'original_episode_title': item['title'],
                'source_processing_mode': 'full_episode_v6_multipart',
                'dialogue_part_count': total_parts,
                'source_characters': len(text),
                'complete_original_provided_to_writer': True,
                'status': 'requires_human_review_not_published',
            }

    return base.save_article_outputs({**item, 'id': item['id'] + '/full'}, cfg, sections, source_meta=source_meta)


def process_topics(item:dict,cfg:dict)->Path:
    base.OUTPUT.mkdir(parents=True,exist_ok=True)
    base.WORK.mkdir(parents=True,exist_ok=True)
    text=_load_complete(item,cfg)
    with tempfile.TemporaryDirectory(prefix='topic_',dir=base.WORK) as td:
        temp=Path(td)
        plan=get_plan(item,cfg,text,temp)
        selected=choose_topics(plan,cfg)
        if not selected:
            raise ValueError('No topic passes minimum editorial score; review output/_topic_plans before forcing a topic')
        successes=[]
        for topic in selected:
            dest=base.OUTPUT/dt.datetime.now().strftime('%Y-%m-%d')/item['id']/topic['id']
            historical = sorted(base.OUTPUT.glob(f'*/{item["id"]}/{topic["id"]}/wechat.md'))
            existing = next((m.parent for m in historical if (m.parent/'wechat.html').exists()), None)
            if not cfg.get('_force') and existing:
                base.log(f'EXISTING DRAFT (skip duplicate model call): {existing}')
                successes.append(existing)
                continue
            source_file=temp/f'focused_{topic["id"]}.txt'
            source_file.write_text(
                base.source_header(item) + '\n【完整英文访谈原文，唯一事实来源】\n'+text+'\n\n'
                +'【本篇选题卡：只是定位与编辑方向；不得替代原文事实】\n'
                +json.dumps({k:topic[k] for k in ('id','title','central_question','editorial_angle','anchor_matches','editorial_risks') if k in topic},ensure_ascii=False,indent=2),
                encoding='utf-8')
            base.log(f'FOCUSED DRAFT [{topic["id"]}]: {topic["title"]}')
            raw=base.opencode_run(source_file,article_prompt(topic,item['title']),cfg['model'],f'write-{topic["id"]}')
            try:
                sections=base.parse_outputs(raw)
                ensure_source_note(sections, item)
                guard_article(sections,cfg)
            except ValueError as exc:
                path=_save_raw(item['id'],topic['id'],raw)
                raise ValueError(f'Topic {topic["id"]} needs editorial attention: {exc}; saved {path}') from exc
            child={**item,'id':item['id']+'/'+topic['id'],'title':topic['title'],'episode_id':item['id'],'topic_id':topic['id']}
            result=base.save_article_outputs(child,cfg,sections,source_meta={
                'original_episode_title':item['title'], 'original_episode_id':item['id'],
                'topic_id':topic['id'], 'topic_title':topic['title'],
                'central_question':topic['central_question'],
                'source_characters':len(text), 'source_processing_mode':'topic_first_full_transcript',
                'complete_original_provided_to_writer':True,
                'topic_plan_path':str(base.OUTPUT/'_topic_plans'/item['id']/'topic_plan.json'),
                'topic_anchor_validation':topic['anchor_validation'],
                'status':'requires_human_review_not_published',
            })
            successes.append(result)
            base.log(f'FOCUSED READY: {result}')
        if not successes:
            raise RuntimeError('No topic drafts saved')
        return successes[0]
