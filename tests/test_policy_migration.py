import json
from pathlib import Path
from tempfile import TemporaryDirectory
from services.reward_policy import RewardPolicyService


def test_legacy_policy_does_not_break_live_route_credit():
    with TemporaryDirectory() as folder:
        path=Path(folder)/'policy.json'
        path.write_text(json.dumps({'waypoint_strategy': {'score': 3}}),encoding='utf-8')
        service=RewardPolicyService(path)
        assert service.snapshot('quick|test').value_estimates=={}
        service.apply_feedback('quick|test','amap_10',1)
        saved=json.loads(path.read_text(encoding='utf-8'))
        assert saved['waypoint_strategy']=={'score':3}
        assert 'quick|test' in saved['contexts']
