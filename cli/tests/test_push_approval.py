from dev_tools.services.submit_pr import _push_approval_actor


def ev(event, actor, label="push-approved"):
    return {"event": event, "actor": actor, "label": label}


def test_only_ari_label_counts():
    assert _push_approval_actor([ev("labeled", "arii")]) == "arii"
    assert _push_approval_actor([ev("labeled", "some-agent")]) != "arii"
    assert _push_approval_actor([]) is None


def test_unlabel_revokes_and_other_labels_ignored():
    events = [ev("labeled", "arii"), ev("labeled", "x", "bug"), ev("unlabeled", "arii")]
    assert _push_approval_actor(events) is None
