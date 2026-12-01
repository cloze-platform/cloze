"""While a reply is written: the study's choice of animation
(ProviderFeatureFlags.writing_indicator; static/participant/writing.js).
The exercise page's side is in test_speakers.py."""
import json

import pytest

from llm_chat.models import AuditLog
from llm_chat.models.settings import WRITING_INDICATORS


@pytest.fixture
def researcher(make_user, login_as):
    return login_as(make_user("prov", role="provider"))


def flags(client):
    return client.get("/api/provider/my-flags").get_json()


def test_a_study_starts_with_bouncing_dots_and_can_choose_any_of_the_four(researcher):
    assert flags(researcher)["writing_indicator"] == "dots"
    for style in WRITING_INDICATORS:
        assert researcher.put("/api/provider/my-flags", json={"writing_indicator": style}).status_code == 200
        assert flags(researcher)["writing_indicator"] == style


@pytest.mark.parametrize("bad", ["typing", "", None, 3, ["robot"]])
def test_anything_else_is_refused(researcher, bad):
    researcher.put("/api/provider/my-flags", json={"writing_indicator": "robot"})
    assert researcher.put("/api/provider/my-flags", json={"writing_indicator": bad}).status_code == 400
    assert flags(researcher)["writing_indicator"] == "robot"


def test_the_audit_log_records_the_change(researcher):
    researcher.put("/api/provider/my-flags", json={"writing_indicator": "pencil"})
    researcher.put("/api/provider/my-flags", json={"writing_indicator": "scribble"})

    last = AuditLog.query.filter_by(action="update_provider_content").order_by(AuditLog.id.desc()).first()
    assert json.loads(last.details)["changes"]["writing_indicator"] == ["pencil", "scribble"]


def test_it_reaches_participants_the_next_time_a_page_loads(researcher):
    changes = researcher.get("/api/provider/study/reach?fields=writing_indicator").get_json()["changes"]
    assert [c["rule"] for c in changes] == ["page_load"]
