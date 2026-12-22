"""按字节容量上限控制的线程安全 LRU 内存缓存单元测试。"""

from __future__ import annotations

import threading

import pytest

from kantu.core.cache import LRUMemoryCache


def test_invalid_max_bytes_raises() -> None:
    """验证非正数容量初始化抛出 ValueError。"""
    with pytest.raises(ValueError):
        LRUMemoryCache(max_bytes=0)
    with pytest.raises(ValueError):
        LRUMemoryCache(max_bytes=-100)


def test_put_get_and_lru_eviction_order() -> None:
    """验证超出容量上限时优先淘汰最久未访问项，且 get 会刷新访问顺序。"""
    cache: LRUMemoryCache[str, str] = LRUMemoryCache(max_bytes=100)

    assert cache.put("a", "img_a", 40) is True
    assert cache.put("b", "img_b", 40) is True
    assert cache.used_bytes == 80

    # 访问 'a'，使 'a' 成为最近使用，'b' 成为最久未使用
    assert cache.get("a") == "img_a"

    # 插入 40 字节的 'c'（80 + 40 > 100），应淘汰 'b' 保留 'a' 和 'c'
    assert cache.put("c", "img_c", 40) is True
    assert cache.contains("a") is True
    assert cache.contains("b") is False
    assert cache.contains("c") is True
    assert cache.used_bytes == 80

    stats = cache.stats()
    assert stats.item_count == 2
    assert stats.hits == 1
    assert stats.misses == 0


def test_overwrite_existing_key_updates_used_bytes() -> None:
    """验证覆盖已有键时精确更新内存占用计数，不发生字节泄漏。"""
    cache: LRUMemoryCache[str, bytes] = LRUMemoryCache(max_bytes=100)
    cache.put("k1", b"1" * 30, 30)
    cache.put("k2", b"2" * 30, 30)
    assert cache.used_bytes == 60

    cache.put("k1", b"1" * 55, 55)
    assert cache.used_bytes == 85
    assert len(cache) == 2


def test_oversized_single_item_rejected() -> None:
    """验证单个超出总上限的超大对象不会被写入缓存，确保内存硬上限绝对不被突破。"""
    cache: LRUMemoryCache[str, str] = LRUMemoryCache(max_bytes=50)
    cache.put("small", "ok", 20)
    assert cache.put("giant", "too_big", 60) is False
    assert cache.contains("giant") is False
    assert cache.used_bytes <= 50


def test_dynamic_shrink_max_bytes() -> None:
    """验证运行时调小缓存上限后立即淘汰超额旧条目。"""
    cache: LRUMemoryCache[int, str] = LRUMemoryCache(max_bytes=100)
    cache.put(1, "v1", 30)
    cache.put(2, "v2", 30)
    cache.put(3, "v3", 30)
    assert cache.used_bytes == 90

    cache.set_max_bytes(60)
    assert cache.used_bytes == 60
    assert cache.contains(1) is False
    assert cache.contains(2) is True
    assert cache.contains(3) is True


def test_multithreaded_concurrent_access() -> None:
    """多线程高并发读写压力测试，验证无死锁且内存占用不越界。"""
    max_cap = 500
    cache: LRUMemoryCache[str, int] = LRUMemoryCache(max_bytes=max_cap)
    errors: list[Exception] = []

    def worker(tid: int) -> None:
        try:
            for i in range(250):
                key = f"k_{(tid + i) % 25}"
                cache.put(key, i, byte_size=35 + (i % 40))
                _ = cache.get(f"k_{i % 25}")
                if i % 50 == 0:
                    st = cache.stats()
                    assert 0 <= st.used_bytes <= st.max_bytes
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(t,)) for t in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    assert 0 <= cache.used_bytes <= max_cap
