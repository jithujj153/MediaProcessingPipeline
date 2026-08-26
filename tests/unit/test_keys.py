from mediaq.queue.keys import QueueKeys


def test_key_namespace_is_consistent():
    keys = QueueKeys(prefix="testq")
    assert keys.queue("critical") == "testq:q:critical"
    assert keys.wake() == "testq:q:wake"
    assert keys.job("abc") == "testq:job:abc"
    assert keys.job_key_prefix() == "testq:job:"
    assert keys.job_key_prefix() + "abc" == keys.job("abc")
    assert keys.inflight_deadlines() == "testq:inflight:deadlines"
    assert keys.delayed() == "testq:delayed"
    assert keys.dlq() == "testq:dlq"
    assert keys.wrr_cursor() == "testq:wrr:cursor"
