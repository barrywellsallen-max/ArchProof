# -*- coding: utf-8 -*-
"""整题截止时间：regulation_qa 开始时创建，传给路由、检索、Judge，各次网络请求的超时都不超过剩余时间。"""
import time


class DeadlineExceeded(RuntimeError):
    pass


class Deadline:
    def __init__(self, seconds):
        self.seconds = seconds
        self.end = time.monotonic() + seconds if seconds else None

    def remaining(self):
        return float("inf") if self.end is None else self.end - time.monotonic()

    def expired(self):
        return self.remaining() <= 0

    def cap(self, timeout):
        """把单次请求超时限制在剩余时间之内；已超时则抛出。"""
        left = self.remaining()
        if left <= 0:
            raise DeadlineExceeded(f"已超出整题时间上限 {self.seconds} 秒")
        return min(timeout, left)

    def check(self, where=""):
        if self.expired():
            raise DeadlineExceeded(f"已超出整题时间上限 {self.seconds} 秒" + (f"（{where}）" if where else ""))


NO_DEADLINE = Deadline(None)
