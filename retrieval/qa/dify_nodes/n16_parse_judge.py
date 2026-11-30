"""输入 text:String、evidence_catalog:Object。
输出 judge:Object、citations:Array[Object]、binding_errors:Array[Object]。
无HTTP请求。quote只来自本次RAG目录；无效依赖按整条要点拒绝。
"""
import json
import math
import re


def unique_object(pairs):
    obj = {}
    for k, v in pairs:
        if k in obj:
            raise ValueError('Judge JSON重复字段：' + k)
        obj[k] = v
    return obj


def invalid_constant(value):
    raise ValueError('Judge JSON非法数值：' + value)


def normalize_evidence_ids(value):
    """仅修复可确定的ID书写差异；未知编号与未知元素一律保留为错误。"""
    if not isinstance(value, list) or any(not isinstance(e, str) for e in value):
        return [], 'INVALID_EVIDENCE_BINDING', '依据ID必须为字符串数组。', ''
    if not value:
        return [], 'EMPTY_EVIDENCE_BINDING', '要点没有绑定依据。', ''
    normalized = [e.strip(' \t\r\n') for e in value]
    rules = []
    if normalized != value:
        rules.append('去除ID两端ASCII空白')
    # 只兼容实测的单依据序列 [":", "e1"]，不任意过滤数组内无效元素。
    if (len(normalized) == 2 and normalized[0] == ':'
            and re.fullmatch(r'[eE][1-9][0-9]*', normalized[1])):
        normalized = normalized[1:]
        rules.append('移除单依据前独立冒号')
    if any(not re.fullmatch(r'[eE][1-9][0-9]*', e) for e in normalized):
        return normalized, 'INVALID_EVIDENCE_ID_FORMAT', '依据ID格式无效；未删除未知元素或猜测编号。', '; '.join(rules)
    lowered = [e.lower() for e in normalized]
    if lowered != normalized:
        rules.append('E前缀统一为e')
    if len(set(lowered)) != len(lowered):
        return lowered, 'DUPLICATE_EVIDENCE_BINDING', '归一化后要点内依据ID重复。', '; '.join(rules)
    return lowered, '', '', '; '.join(rules)


def main(text, evidence_catalog):
    if not isinstance(text, str) or not text.strip():
        raise ValueError('Judge text为空；请绑定Judge的正式text输出')
    try:
        judge = json.loads(text, object_pairs_hook=unique_object, parse_constant=invalid_constant)
    except json.JSONDecodeError as e:
        raise ValueError('Judge未输出完整JSON；整体停止，不用空引用掩盖异常') from e
    required = {'answer_mode', 'coverage_ratio', 'supported_aspects', 'missing_aspects',
                'judge_reason', 'final_answer', 'answer_items'}
    if not isinstance(judge, dict) or set(judge) != required:
        raise ValueError('Judge必须使用v3 Schema：七个顶层字段，模型不再生成citations')
    mode, ratio = judge['answer_mode'], judge['coverage_ratio']
    if mode not in ('FULL', 'LIMITED', 'FALLBACK'):
        raise ValueError('answer_mode无效')
    if type(ratio) not in (float, int) or not math.isfinite(ratio) or not 0 <= ratio <= 1:
        raise ValueError('coverage_ratio不是0~1有限数字')
    for k in ('supported_aspects', 'missing_aspects'):
        if not isinstance(judge[k], list) or any(not isinstance(s, str) for s in judge[k]):
            raise ValueError(k + '必须是字符串数组')
    if not isinstance(judge['judge_reason'], str) or not judge['judge_reason'].strip():
        raise ValueError('judge_reason必须非空')
    if judge['final_answer'] != '由下游汇总节点生成。':
        raise ValueError('final_answer必须是约定的固定占位文字')
    items = judge['answer_items']
    if not isinstance(items, list) or (mode != 'FALLBACK' and not items):
        raise ValueError('FULL/LIMITED必须包含answer_items')
    if mode == 'FALLBACK' and (items or judge['supported_aspects'] or ratio != 0):
        raise ValueError('FALLBACK必须无要点、无支持方面，coverage_ratio为0')
    if (not isinstance(evidence_catalog, dict) or evidence_catalog.get('version') != 'evidence_ids_v3'
            or not isinstance(evidence_catalog.get('entries'), dict)):
        raise ValueError('evidence_catalog必须绑定本次新增整理节点的Object输出')
    entries = evidence_catalog['entries']
    fields = ('standard_name', 'standard_code', 'clause_id', 'quote')
    for eid, rec in entries.items():
        if (not isinstance(eid, str) or not re.fullmatch(r'e[1-9][0-9]*', eid)
                or not isinstance(rec, dict) or rec.get('evidence_id') != eid
                or any(not isinstance(rec.get(k), str) or not rec[k].strip() for k in fields)):
            raise ValueError('候选目录结构损坏，整体停止')
    citations, binding_errors, mapped_items, normalizations = [], [], [], []
    seen_items, eid_to_cid = set(), {}
    for item in items:
        if not isinstance(item, dict) or set(item) != {'item_id', 'text', 'evidence_ids'}:
            raise ValueError('要点必须含item_id、text、evidence_ids三个字段')
        iid = item['item_id']
        if not isinstance(iid, str) or not re.fullmatch(r'a[1-9][0-9]*', iid) or iid in seen_items:
            raise ValueError('item_id无效或重复，无法可靠定位要点')
        seen_items.add(iid)
        if not isinstance(item['text'], str) or not item['text'].strip():
            raise ValueError('要点text必须非空字符串')
        original_deps = item['evidence_ids']
        deps, code, reason, normalization_rule = normalize_evidence_ids(original_deps)
        if not code and any(e not in entries for e in deps):
            code, reason = 'UNKNOWN_EVIDENCE_ID', '绑定了本次候选目录不存在的依据ID。'
        if normalization_rule:
            normalizations.append({'item_id': iid, 'original_evidence_ids': original_deps,
                                   'normalized_evidence_ids': deps, 'rule': normalization_rule})
        mapped = {'item_id': iid, 'text': item['text'], 'citation_ids': [],
                  'evidence_ids': deps if isinstance(deps, list) and all(isinstance(e, str) for e in deps) else []}
        if code:
            binding_errors.append({'item_id': iid, 'evidence_ids': mapped['evidence_ids'],
                                   'reason_code': code, 'reason': reason})
        else:
            for eid in deps:
                if eid not in eid_to_cid:
                    cid = 'c' + str(len(citations) + 1)
                    eid_to_cid[eid] = cid
                    citations.append({'citation_id': cid, **{k: entries[eid][k] for k in fields}})
                mapped['citation_ids'].append(eid_to_cid[eid])
        mapped_items.append(mapped)
    judge['answer_items'] = mapped_items
    judge['citations'] = citations
    judge['binding_errors'] = binding_errors
    judge['evidence_id_to_citation_id'] = eid_to_cid
    # 仅保存在解析节点judge中供调试；不改变前端、汇总及HTTP的现有契约。
    judge['binding_normalizations'] = normalizations
    # 不允许“原文必须出现在final_answer中”等旧限制；正文由程序组装。
    return {'judge': judge, 'citations': citations, 'binding_errors': binding_errors}
