// All of these are activity ideas, not observations about nearby places or weather.
const ideas = [
  { title: "徒步", icon: "mountain", name: "山野轻徒步", note: "找一条森林公园里的郊野径",
    words: /徒步|走山路|走走山路|走个步道|走步道/, tip: "先找森林公园或郊野径，核对开放入口和步道公告。带好水，给返程留足时间。" },
  { title: "散步", icon: "trees", name: "公园漫步", note: "留半小时，沿着绿道走走",
    words: /散散步|散步|遛弯儿?|走一走|走走|逛公园|逛逛公园/, tip: "可以选公园环道或滨水绿道。晚间优先考虑有照明、方便折返的路段。" },
  { title: "喝咖啡", icon: "coffee", name: "街角咖啡", note: "去附近的咖啡馆坐一坐",
    words: /喝(?:一杯|杯|点|个)?咖啡|喝拿铁/, tip: "可以找街边咖啡馆或商场内的门店，出发前核对营业时间和具体分店。" },
  { title: "看海", icon: "waves", name: "海边吹风", note: "找一处海滨公园，看看海",
    words: /看看海|看海|海边吹吹?风|海边走走|吹吹海风/, tip: "可以先找海滨公园的公共入口。出发前确认潮汐、海边天气和开放区域。" },
  { title: "爬山", icon: "mountain", name: "登高望远", note: "从山脚的登山口出发",
    words: /爬爬山|爬山|登山|登高/, tip: "先核对登山口和下山路线。驾车时间不含登山时间，留意天黑前的返程安排。" },
  { title: "跑步", icon: "footprints", name: "轻松慢跑", note: "找一段少过街的公园跑道",
    words: /跑跑步|跑步|晨跑|夜跑|慢跑/, tip: "优先找绿道或体育公园的环形跑道。夜跑前确认照明和开放时段。" },
  { title: "骑行", icon: "bike", name: "绿道骑行", note: "换个速度看看这座城",
    words: /骑行|骑车|骑自行车|骑单车/, tip: "可以找自行车道或允许骑行的绿道。确认通行规则和还车点，带上头盔。" },
  { title: "露营", icon: "tent", name: "近郊露营", note: "挑一个能预约的营地",
    words: /露营|野营|搭帐篷/, tip: "先确认营地能否搭帐篷、是否允许过夜和预约要求，再安排装备和交通。" },
  { title: "赏花", icon: "flower", name: "植物园赏花", note: "看看当季的花和林荫小径",
    words: /赏花|看看花|看花/, tip: "可以从植物园和城市花园选起。花期和开放时间以园方公告为准。" },
  { title: "看电影", icon: "cinema", name: "城市影院", note: "给自己留一场电影的时间",
    words: /看(?:一场|场|个)?电影|观影/, tip: "先核对影院分店、场次和散场时间，再安排返程。" },
];

function today(now = new Date(), batch = 0) {
  const hour = now.getHours();
  const evening = hour >= 18 || hour < 6;
  const weekend = [0, 6].includes(now.getDay());
  const period = evening ? "夜间" : hour < 12 ? "上午" : hour < 14 ? "午间" : "下午";
  const pool = evening ? [9, 1, 2, 5] : weekend ? [0, 3, 7, 6, 4, 8, 1, 2, 9] :
    hour < 11 ? [5, 6, 1, 0, 8, 2, 3, 4, 7] : [2, 1, 8, 0, 6, 9, 3, 4, 5];
  const offset = (now.getDate() % 3) + batch * 3;
  return {
    date: (now.getMonth() + 1) + "月" + now.getDate() + "日  星期" + "日一二三四五六"[now.getDay()],
    period,
    tip: evening ? "记得查好关门时间和返程末班车。" :
      weekend ? "周末去热门场馆，先看看是否要预约。" :
      hour < 10 ? "早高峰出发，给停车和进站留点时间。" :
      hour < 16 ? "户外走走，记得带水，留好返程时间。" :
      "临近下班，出发前再查一次沿途路况。",
    picks: [0, 1, 2].map(i => {
      const { title, icon, name, note } = ideas[pool[(offset + i) % pool.length]];
      return { title, icon, name, note };
    }),
  };
}

module.exports = { today, ideas };
