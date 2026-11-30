"""仅连接CLARIFY分支。输入query_understanding:Object。
输出answer/answer_source/answer_mode:String、retrieved_evidence/retrieved_context_raw:Array[Object]、citation_audit:Object。
另输出response_json:String供分支汇合；null保留在JSON内部，不引用其他分支。
"""
import json


def main(query_understanding):
    if not isinstance(query_understanding, dict):
        raise ValueError('query_understanding必须绑定Query Understanding LLM的structured_output')
    if query_understanding.get('route') != 'CLARIFY':
        raise ValueError('本节点仅处理CLARIFY分支，请检查连线，不能用它替代规范回答')
    message = query_understanding.get('clarification_message')
    if isinstance(message, str) and message.strip():
        answer = message.strip()
        source = 'clarification_message'
    else:
        missing = query_understanding.get('missing_information')
        fields = list(dict.fromkeys(s.strip() for s in missing
                                   if isinstance(s, str) and s.strip())) if isinstance(missing, list) else []
        if fields:
            answer = '为便于进一步检索，请补充以下信息：\n' + '\n'.join(
                str(i) + '. ' + value for i, value in enumerate(fields, 1))
            source = 'missing_information'
        else:
            answer = '请补充您要确认的具体规范要求或适用场景，以便进一步检索。'
            source = 'default_clarification'
    if not answer.startswith('【回答】'):
        answer = '【回答】\n\n' + answer
    response = {'answer': answer, 'answer_mode': None, 'retrieved_evidence': None,
                'retrieved_context_raw': None, 'citation_audit': None}
    return {**response, 'answer_source': source,
            'response_json': json.dumps(response, ensure_ascii=False)}
