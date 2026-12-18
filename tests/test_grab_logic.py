# -*- coding: utf-8 -*-
"""小圆钮投递逻辑（background.js handleGrab）行为回归。

用 Node 跑真实的 background.js（mock 掉 chrome.* 和 fetch），验证：
  · 抖音/B站这类软件自己能解析的站：优先送整页链接（页面没被收下再退回直链）；
  · 其他站：有完整直链送直链，没有 / 只有分片就退到整页解析，不再直接报没抓到。
"""
import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BG = os.path.join(ROOT, "browser-extension", "background.js")

HARNESS = r"""
const fs = require('fs');
const vm = require('vm');
const BG = process.argv[2];
const code = fs.readFileSync(BG, 'utf8');

const posted = [];
let listener = null;
const store = { port: 8765 };
const noop = { addListener() {} };

function okJson(v) { return { ok: true, json: async () => v }; }
const fetchMock = async (url, opts) => {
  url = String(url);
  if (url.includes('/api/ping')) return okJson({ ok: true, ext_version: '1.2.10' });
  if (url.includes('/api/add')) {
    posted.push(JSON.parse(opts.body));
    return okJson({ ok: true, added: [{ id: 't1', platform: 'douyin' }] });
  }
  return { ok: false, json: async () => ({ ok: false }) };
};

global.chrome = {
  runtime: {
    getManifest: () => ({ version: '1.2.10' }),
    onMessage: { addListener(fn) { listener = fn; } },
    onInstalled: noop, onStartup: noop,
    lastError: null, reload() {},
  },
  storage: {
    local: {
      get(key, cb) {
        const out = {};
        if (typeof key === 'string') out[key] = store[key];
        else if (Array.isArray(key)) key.forEach(k => { out[k] = store[k]; });
        if (cb) cb(out);
        return Promise.resolve(out);
      },
      set(obj, cb) { Object.assign(store, obj); if (cb) cb(); return Promise.resolve(); },
    },
  },
  alarms: { create() {}, clear() {}, onAlarm: noop },
  webRequest: { onBeforeRequest: { addListener(fn) { global.__wr = fn; } } },
  tabs: { onRemoved: noop, onUpdated: noop,
          query: async () => [global.__tab || { id: 7, url: 'https://www.douyin.com/hot', title: '抖音热点榜' }],
          sendMessage: async (id, m) => (m && m.type === 'vdl-pagelink'
            ? { ok: true, page: "https://www.douyin.com/video/7715041363360228772" }
            : { items: [] }),
          create() {}, remove() {} },
  downloads: { download(opts, cb) { if (cb) cb(9); } },
  cookies: { getAll: async () => [], onChanged: noop },
};
global.fetch = fetchMock;

vm.runInThisContext(code, { filename: BG });
if (!listener) throw new Error('没挂上 onMessage 监听');

function send(msg, sender) {
  return new Promise((resolve, reject) => {
    let done = false;
    const timer = setTimeout(() => { if (!done) reject(new Error('消息没回')); }, 5000);
    const ret = listener(msg, sender, (res) => {
      if (done) return;
      done = true; clearTimeout(timer); resolve(res);
    });
    if (ret !== true && !done) { done = true; clearTimeout(timer); resolve(undefined); }
  });
}

function grab(page, srcs) {
  posted.length = 0;
  return send({
    type: 'vdl-grab', page, title: '测试标题', srcs: srcs || [], poster: ''
  }, { tab: { id: 7, url: page } });
}

function textOf(body) { return body && body.blocks && body.blocks[0] && body.blocks[0].text; }

(async () => {
  const out = [];
  const ok = (cond, msg) => { if (!cond) throw new Error(msg); out.push(msg); };

  // 1) 抖音页、页面没给地址（blob 播放）：整页链接交给软件解析
  const DY = 'https://www.douyin.com/video/7715041363360228772';
  let r = await grab(DY, []);
  ok(r && r.ok && r.tip.includes('解析'), '抖音页没直链 → 回执是已交解析：' + JSON.stringify(r));
  ok(posted.length === 1 && textOf(posted[0]) === DY, '抖音页投的是整页链接，不是报「没抓到」：' + JSON.stringify(posted));
  ok(posted[0].blocks[0].referer === DY, 'Referer 带当前页');

  // 2) 抖音页即使抓到了 mp4 直链，也优先整页（画质/签名都更稳）
  r = await grab(DY, ['https://v3-web.douyinvod.com/abc/video.mp4']);
  ok(r && r.ok && posted.length === 1 && textOf(posted[0]) === DY,
     '抖音页优先送整页，而不是 CDN 直链：' + JSON.stringify(posted));

  // 3) 普通站有完整直链：送直链
  const EX = 'https://www.example.com/watch/1';
  const MP4 = 'https://cdn.example.com/v/movie.mp4';
  r = await grab(EX, [MP4]);
  ok(r && r.ok && posted.length === 1 && textOf(posted[0]) === MP4,
     '普通站有 mp4 直链就送直链：' + JSON.stringify(posted));

  // 4) 普通站啥也没抓到：退到整页解析
  r = await grab(EX, []);
  ok(r && r.ok && posted.length === 1 && textOf(posted[0]) === EX,
     '普通站没直链 → 整页交给软件解析：' + JSON.stringify(posted));

  // 5) 普通站只抓到 .m4s 分片：也退到整页解析
  r = await grab(EX, ['https://cdn.example.com/v/seg-1.m4s']);
  ok(r && r.ok && posted.length === 1 && textOf(posted[0]) === EX,
     '只有 .m4s 分片 → 退到整页解析：' + JSON.stringify(posted));

  // 6) 普通站有多个地址时按优先级挑（m3u8 > mp4）
  r = await grab(EX, ['https://cdn.example.com/v/movie.mp4', 'https://cdn.example.com/v/master.m3u8']);
  ok(textOf(posted[0]) === 'https://cdn.example.com/v/master.m3u8',
     '多个地址挑优先级最高的 m3u8：' + JSON.stringify(posted));

  // 7) 推荐页里的小圆钮：标签页是推荐页、msg.page 是从卡片里抠出的单条作品链接
  //    → 必须投单条链接，不能拿标签页的推荐页地址去解析
  const FEED = 'https://www.douyin.com/jingxuan';
  posted.length = 0;
  r = await send({
    type: 'vdl-grab', page: DY, title: '测试标题', srcs: [], poster: ''
  }, { tab: { id: 8, url: FEED } });
  ok(r && r.ok && posted.length === 1 && textOf(posted[0]) === DY,
     '内容脚本给的单条链接优先于标签页推荐页地址：' + JSON.stringify(posted));
  // 普通站：msg.page 是单条页、标签页是列表页，直链投递时 Referer 用标签页地址
  const EX2 = 'https://www.example.com/watch/1';
  const LIST = 'https://www.example.com/list';
  posted.length = 0;
  r = await send({
    type: 'vdl-grab', page: EX2, title: '测试标题', srcs: [MP4], poster: ''
  }, { tab: { id: 9, url: LIST } });
  ok(posted.length === 1 && textOf(posted[0]) === MP4 &&
     posted[0].blocks[0].referer === LIST,
     '普通站直链的 Referer 取标签页地址，不拿单条页地址顶替：' + JSON.stringify(posted));

  // 8) 抖音 CDN 无后缀视频/音频流：webRequest 监听能收进媒体列表
  const DY_VID = 'https://v11-weba.douyinvod.com/8dcf/video/tos/cn/tos-cn-ve-15/oEXgwWBwAKBA0zD1ew1BAy25LigQIAiXAAAifB/media-video-hvc1/?a=6383&mime_type=video_mp4&br=365';
  const DY_AUD = 'https://v11-weba.douyinvod.com/8dcf/video/tos/cn/tos-cn-ve-15/oIA2JwIgDkAi1i0dA2eWzifwABB5ABAgyAN1KX/media-audio-und-mp4a/?a=6383&mime_type=video_mp4&br=47';
  const WR = global.__wr;
  ok(typeof WR === 'function', 'webRequest 监听挂上了');
  WR({ tabId: 7, url: DY_VID });
  WR({ tabId: 7, url: DY_AUD });
  WR({ tabId: 7, url: 'https://v11-weba.douyinvod.com/8dcf/video/tos/cn/tos-cn-ve-15/abc/media-video-avc1/?a=1' });
  WR({ tabId: 7, url: 'https://www.douyin.com/aweme/v1/web/aweme/detail/?aweme_id=1' });
  r = await send({ type: 'listall' }, {});
  const its = (r && r.items) || [];
  const u = its.map(x => x.url);
  ok(u.includes(DY_VID) && u.includes(DY_AUD), '抖音无后缀视频流/音频流都进列表：' + JSON.stringify(u));
  ok(!u.some(x => x.includes('aweme/detail')), '普通 JSON 接口不会混进媒体列表');
  const vItem = its.find(x => x.url === DY_VID) || {};
  const aItem = its.find(x => x.url === DY_AUD) || {};
  ok(vItem.type === 'video' && /视频流/.test(vItem.label || ''), '视频流归到视频分类：' + JSON.stringify(vItem));
  ok(aItem.type === 'audio' && /音频/.test(aItem.label || ''), '音频流归到音频分类：' + JSON.stringify(aItem));

  // 9) 解析整页：抖音热点榜页先问内容脚本要单条作品链接
  global.__tab = { id: 7, url: 'https://www.douyin.com/hot', title: '抖音热点榜' };
  posted.length = 0;
  r = await send({ type: 'parsepage' }, {});
  ok(r && r.ok && posted.length === 1 && textOf(posted[0]) === DY,
     '热点榜页解析整页 → 投的是单条作品链接，不是 /hot：' + JSON.stringify(posted));
  ok(posted[0].blocks[0].referer === 'https://www.douyin.com/hot', 'Referer 仍是标签页地址');

  // 10) 普通站解析整页不被改写
  global.__tab = { id: 7, url: 'https://www.example.com/watch/1', title: '普通页' };
  posted.length = 0;
  r = await send({ type: 'parsepage' }, {});
  ok(posted.length === 1 && textOf(posted[0]) === 'https://www.example.com/watch/1',
     '普通站解析整页照旧投当前页：' + JSON.stringify(posted));

  // 11) 弹窗点抖音 CDN 分离流下载：改投这条视频的作品页链接（带声音完整版）
  global.__tab = { id: 7, url: 'https://www.douyin.com/video/7716500383991958834', title: '某条抖音' };
  posted.length = 0;
  r = await send({ type: 'graburl', url: DY_VID, referer: global.__tab.url, title: '某条抖音' }, {});
  ok(r && r.ok && posted.length === 1 && textOf(posted[0]) === DY,
     '抖音流媒体点下载 → 投单条作品页链接而不是无声分离流：' + JSON.stringify(posted));

  // 12) 普通站的普通直链点下载：原样投直链，不掺和
  posted.length = 0;
  r = await send({ type: 'graburl', url: 'https://cdn.example.com/v/movie.mp4', referer: 'https://www.example.com/watch/1', title: 'x' }, {});
  ok(posted.length === 1 && textOf(posted[0]) === 'https://cdn.example.com/v/movie.mp4',
     '普通直链点下载照旧投原地址：' + JSON.stringify(posted));

  console.log('全部通过：' + out.length + ' 项');
  out.forEach(m => console.log('  OK ' + m));
})().catch((e) => { console.error('FAIL', e && e.stack || e); process.exit(1); });
"""


def main():
    fd, path = tempfile.mkstemp(suffix=".js", prefix="vdl_grab_logic_")
    os.close(fd)
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(HARNESS)
        p = subprocess.run(["node", path, BG], capture_output=True, timeout=60)
        print(p.stdout.decode("utf-8", "replace"))
        if p.returncode != 0:
            print(p.stderr.decode("utf-8", "replace"))
            sys.exit(1)
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


if __name__ == "__main__":
    main()
