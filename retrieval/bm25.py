# -*- coding: utf-8 -*-
"""按字切分的 BM25（纯 Python 实现，不依赖 jieba / rank_bm25）。混合检索实验（10/18）用。

预处理：全角转半角 → 统一规范编号写法（"GB 50016""GB/T 50016" 中的空格去掉）→ 字母转大写 → 去除空白和标点
（只保留字母、数字、汉字等 isalnum() 为真的字符）。
检索单元：预处理后的字二元组和三元组，两者都用。
打分：BM25，k1=1.5、b=0.75；IDF 用 log(1 + (N - df + 0.5) / (df + 0.5))，保证非负。
查询中重复出现的检索单元按出现次数累加（原问题与改写关键词拼接后即为"权重相同"）。
"""
import math
import re
from collections import Counter, defaultdict

_WIDTH = {i: i - 0xFEE0 for i in range(0xFF01, 0xFF5F)}
_WIDTH[0x3000] = 0x20
_CODE_RE = re.compile(r"\b(GB|JGJ|CJJ|CECS|DBJ|DB)\s*(/\s*T)?\s*(\d)", re.I)


def preprocess(text):
    t = (text or "").translate(_WIDTH)
    t = _CODE_RE.sub(lambda m: m.group(1) + ("/T" if m.group(2) else "") + m.group(3), t)
    t = t.upper()
    return "".join(ch for ch in t if ch.isalnum())


def ngrams(text, ns=(2, 3)):
    s = preprocess(text)
    out = []
    for n in ns:
        out.extend(s[i:i + n] for i in range(len(s) - n + 1))
    return out


class CharNgramBM25:
    def __init__(self, docs, k1=1.5, b=0.75):
        self.k1, self.b = k1, b
        self.n = len(docs)
        self.doc_len = []
        self.index = defaultdict(list)  # 检索单元 → [(文档下标, 词频)]
        for i, d in enumerate(docs):
            tf = Counter(ngrams(d))
            self.doc_len.append(sum(tf.values()))
            for term, c in tf.items():
                self.index[term].append((i, c))
        self.avgdl = sum(self.doc_len) / self.n if self.n else 0
        self.idf = {t: math.log(1 + (self.n - len(p) + 0.5) / (len(p) + 0.5)) for t, p in self.index.items()}

    def scores(self, query_terms):
        k1, b, avgdl = self.k1, self.b, self.avgdl
        out = defaultdict(float)
        for term, qtf in Counter(query_terms).items():
            postings = self.index.get(term)
            if not postings:
                continue
            idf = self.idf[term]
            for i, tf in postings:
                out[i] += qtf * idf * tf * (k1 + 1) / (tf + k1 * (1 - b + b * self.doc_len[i] / avgdl))
        return out

    def top(self, query_terms, k):
        s = self.scores(query_terms)
        return sorted(s.items(), key=lambda x: (-x[1], x[0]))[:k]
