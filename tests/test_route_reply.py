from services.route_reply import build_route_reply


def test_route_reply_describes_order_and_real_main_road():
    report={'status':'success','destination_name':'图书馆','distance_km':8.4,'eta_minutes':21,
            'traffic_lights':5,'intent':{'preference':'min_traffic_lights'},
            'pois':[{'role':'waypoint','name':'花店'},{'role':'destination','name':'图书馆'},
                    {'role':'waypoint','name':'公园'}],
            'steps':['沿滨海大道向东行驶2公里','右转进入科苑路行驶300米'],
            'alternatives':[{'validation_passed':True}]*3,
            'validation':{'passed':True,'issues':[]}}
    text=build_route_reply(report)
    assert text.index('花店')<text.index('公园')<text.index('图书馆')
    assert '8.4' in text and '21' in text and '滨海大道' in text
    assert '5' in text and '候选' in text
    assert '晴' not in text and '绝对安全' not in text


def test_unknown_lights_and_tolls_are_not_invented():
    text=build_route_reply({'status':'success','destination_name':'公园','distance_km':2,
                           'eta_minutes':8,'traffic_lights':None,'tolls':None,
                           'intent':{'preference':'min_traffic_lights'}})
    assert '0个' not in text and '0元' not in text and '未知' in text


def test_risk_reply_explains_conflict_and_actual_attempts():
    text=build_route_reply({'status':'no_feasible_route','reason':'超过10分钟到达时限。',
                           'alternatives':[{},{}],
                           'next_actions':['延长到达时间','调整途经点']})
    assert '10分钟' in text and '延长到达时间' in text and '2' in text
    assert '带你出发' not in text


def test_clarification_reply_asks_for_the_actual_missing_place():
    text=build_route_reply({'status':'needs_clarification',
                           'clarification':{'prompt':'您想去哪个人民公园？','pending_slots':[{}]}})
    assert '确认' in text and '人民公园' in text


def test_service_reply_does_not_pretend_to_have_a_route():
    text=build_route_reply({'status':'temporarily_unavailable','reason':'地图查询暂时超时。',
                           'next_actions':['稍后重试']})
    assert '超时' in text and '重试' in text
    assert '路线已经' not in text


def test_rejected_validation_never_sounds_ready_to_depart():
    text=build_route_reply({'status':'success','destination_name':'公园',
                           'validation':{'passed':False,'issues':[]},
                           'reason':'路线有限行冲突。'})
    assert '帮你挑好了' not in text
    assert '限行冲突' in text


def test_route_description_prefers_longer_road_sections():
    text=build_route_reply({'status':'success','destination_name':'公园','steps':[
        '沿小区路行驶100米','沿机场高速向南行驶8公里','沿滨海大道行驶3公里']})
    assert '机场高速' in text and '滨海大道' in text
    assert '小区路' not in text


def test_unnamed_road_placeholders_are_not_used_as_a_route_description():
    text=build_route_reply({'status':'success','destination_name':'公园',
                           'steps':['沿当前道路行驶10公里','沿福龙路行驶3公里']})
    assert '当前道路' not in text and '福龙路' in text
