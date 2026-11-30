"""Dify Python3; 输入 retrieval_results:Array[Object]。
输出 evidence_context:String、evidence_catalog:Object。只解析父段content，不读取校对库。
"""
import json
import re


def main(retrieval_results):
    if not isinstance(retrieval_results, list):
        raise ValueError('retrieval_results必须绑定变量聚合器的数组输出')
    catalog = {'version': 'evidence_ids_v3', 'entries': {}, 'errors': [], 'conflicts': []}
    seen, identities = {}, {}

    def error(path, code, message, block=None):
        catalog['errors'].append({'source_path': path, 'block': block,
                                  'reason_code': code, 'reason': message})

    def walk(value, path):
        if isinstance(value, list):
            for i, item in enumerate(value):
                yield from walk(item, path + '[' + str(i) + ']')
        elif isinstance(value, dict):
            yield path, value
        else:
            error(path, 'INVALID_RETRIEVAL_ITEM', '检索项不是对象，未用于回答。')

    def trim_delimiters(value):
        # 只去掉结构分隔符所在的独立首尾行，不替换正文中的文字。
        lines = value.splitlines(keepends=True)
        while lines and lines[0].strip() in ('', '[PARENT]', '[CHILD]'):
            lines.pop(0)
        while lines and lines[-1].strip() in ('', '[PARENT]', '[CHILD]'):
            lines.pop()
        return ''.join(lines).strip()

    for path, item in walk(retrieval_results, 'retrieval_results'):
        content = item.get('content')
        if not isinstance(content, str) or not content.strip():
            error(path, 'NO_PARENT_CONTENT', '缺少父段content；不以命中的子段冒充完整父段。')
            continue
        meta = item.get('metadata') if isinstance(item.get('metadata'), dict) else {}
        starts = [m.start() for m in re.finditer('【规范】', content)]
        if not starts:
            error(path, 'UNSUPPORTED_FORMAT', '未找到【规范】标记，请确认传入父子RAG检索结果。')
            continue
        if trim_delimiters(content[:starts[0]]):
            error(path, 'UNPARSED_PREFIX', '首个规范标记前有未识别内容，未加入依据。')
        for index, start in enumerate(starts):
            end = starts[index + 1] if index + 1 < len(starts) else len(content)
            raw = trim_delimiters(content[start:end])
            if raw.count('【正文】') != 1:
                error(path, 'AMBIGUOUS_BODY', '正文标记缺失或重复，未猜测条文边界。', index)
                continue
            header, quote = raw.split('【正文】', 1)
            quote = quote.strip()
            # 11/05 改动：规范编号允许带一层版次括号（"GB 50016-2014（2018年版）"），原规则遇到嵌套括号整块排除。
            sm = re.match(r'^【规范】\s*([^｜|\n]+?)[（(]\s*((?:[^（）()\n]|[（(][^（）()\n]*[）)])+)[）)]\s*(?:[｜|]|$)', header)
            # 10/19 改动：条文号允许附录条文（A.0.1）。v2 知识库收录了附录条文，原规则会把它们当作无法识别的条文排除。
            # 11/05 改动：条文号允许末尾一个字母后缀（GB 50016 2018 年局部修订新增的 5.1.3A 等）。
            cm = re.search(r'【条文】\s*((?:[0-9]+|[A-Z])(?:\.[0-9]+){2,}[A-Z]?)\s*(?:[｜|]|$)', header)
            markers = re.findall(r'【([^】]+)】', header)
            if (not sm or not cm or len(markers) != len(set(markers)) or
                    any(k not in ('规范', '层级', '条文', '属性', '校核') for k in markers) or
                    not quote or re.search(r'(?m)^\s*\[(?:PARENT|CHILD)\]\s*$', quote)):
                error(path, 'INVALID_IDENTITY_OR_BOUNDARY', '规范身份、正文或条文边界无法明确识别。', index)
                continue
            name, code = sm.group(1).strip(), sm.group(2).strip()
            clause = cm.group(1)
            # 11/05 改动：年份之后允许"（2018年版）"这类版次说明，其余要求不变（仍须有含年份的完整编号）。
            if not name or not re.fullmatch(r'[A-Za-z][A-Za-z0-9 /._-]*-\d{4}(?:[（(]\d{4}\s*年版[）)])?', code):
                error(path, 'MISSING_STANDARD_VERSION', '规范名称或含年份的完整规范编号无效。', index)
                continue
            hm = re.search(r'【层级】(.*?)(?=【|$)', header, re.S)
            am = re.search(r'【属性】(.*?)(?=【|$)', header, re.S)
            attrs = am.group(1).strip(' ｜|\r\n') if am else ''
            hierarchy = hm.group(1).strip(' ｜|\r\n') if hm else ''
            if '【校核】' in header and '待复核' in header:
                error(path, 'SOURCE_REVIEW_PENDING', '该记录标记待复核，未加入可选依据。', index)
                continue
            pm = re.search(r'(?:^|[｜|])\s*页\s*=\s*([^｜|]+)', attrs)
            provenance = {'source_path': path, 'block': index, 'start': start, 'end': end,
                          'dataset_id': meta.get('dataset_id'), 'document_id': meta.get('document_id'),
                          'segment_id': meta.get('segment_id'), 'document_name': meta.get('document_name'),
                          'rank': meta.get('position'), 'score': meta.get('score')}
            # 精确去重，不折叠标点、大小写、单位上标或正文内部空格。
            key = (name, code, clause, hierarchy, attrs, quote)
            if key in seen:
                catalog['entries'][seen[key]]['sources'].append(provenance)
                continue
            eid = 'e' + str(len(catalog['entries']) + 1)
            seen[key] = eid
            catalog['entries'][eid] = {'evidence_id': eid, 'standard_name': name,
                'standard_code': code, 'clause_id': clause, 'hierarchy': hierarchy,
                'attributes': attrs, 'pdf_page': pm.group(1).strip() if pm else '',
                'quote': quote, 'sources': [provenance], 'conflicting_evidence_ids': []}
            identity = (name, re.sub(r'\s+', '', code), clause)
            identities.setdefault(identity, []).append(eid)
    for ids in identities.values():
        # 同版本同条号但正文或属性不同，保留独立候选并明确冲突。
        variants = {(catalog['entries'][i]['quote'], catalog['entries'][i]['attributes']) for i in ids}
        if len(variants) > 1:
            catalog['conflicts'].append({'evidence_ids': ids, 'reason': '同规范版本、同条号存在不同正文或属性，未拼接。'})
            for eid in ids:
                catalog['entries'][eid]['conflicting_evidence_ids'] = [i for i in ids if i != eid]
    fields = ('evidence_id', 'standard_name', 'standard_code', 'clause_id', 'hierarchy',
              'attributes', 'quote', 'conflicting_evidence_ids')
    context = {'evidence': [{k: row[k] for k in fields} for row in catalog['entries'].values()],
               'excluded_block_count': len(catalog['errors'])}
    serialized = json.dumps(context, ensure_ascii=False, separators=(',', ':'))
    # 不静默截断条文。若平台上限更低，按错误提示调整检索数量或代码节点上限。
    if len(serialized) > 75000:
        raise ValueError('候选正文超过75000字符；请减少上游召回重复/数量，不截断条文后继续。')
    return {'evidence_context': serialized, 'evidence_catalog': catalog}
