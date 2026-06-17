#!/usr/bin/env python3
"""微信读书整本抓取脚本 — WebBridge 翻页 + tesseract OCR → markdown

设计动机:
  weread reader 页正文在 iframe (Next.js SSR) 里且 markdown 字段为空,
  文本提取不可行,只能 OCR 截图。OCR 准确率受字体 + 暗色主题影响
  (实测 ~85-90%),同时保存原图供校对。

已知限制:
  - 暗色主题下 OCR 准确率 ~85-90%,文字有形近字错字需校对
  - 主题切换按钮 (className 含 "white") 经测试点击无效,放弃亮色优化
  - 全书完检测依赖 body 内出现"全书完"等关键词;若 weread UI 变化需更新

用法:
    python weread_dump.py --book-url https://weread.qq.com/web/reader/<bookId>
    python weread_dump.py --book-url <url> --max-pages 30 --render-wait 10 --jitter 3
    python weread_dump.py --book-url <url> --start-page 36  # 限流恢复后续抓
    python weread_dump.py --book-url <url> --output-dir /tmp/weread_out

反反爬延迟策略:
  每页基础等待 --render-wait (默认 10s) + 随机延迟 uniform(0, --jitter) (默认 3s)
  实际 sleep = 10~13s/页,模拟人阅读翻页节奏。weread 反爬对过快翻页敏感,
  触发后会显示"加载失败,请点击重试" — 脚本会自动 click 重试并重 OCR。

依赖:
    - Kimi WebBridge daemon 在 127.0.0.1:10086 监听
    - Chrome 扩展已连接 + 用户已登录微信读书
    - tesseract-ocr + tesseract-ocr-chi-sim 已装 (apt install)
    - pip install pillow tqdm
"""
import argparse
import json
import logging
import os
import random
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional
from urllib.error import URLError
from urllib.request import Request, urlopen

try:
    from tqdm import tqdm
except ImportError:
    tqdm = None  # 退化到 print 进度

try:
    from PIL import Image, ImageOps
except ImportError:
    print("ERROR: pillow 未安装。运行: pip install pillow", file=sys.stderr)
    sys.exit(2)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger(__name__)

WEBBRIDGE_ENDPOINT = "http://127.0.0.1:10086/command"
HTTP_TIMEOUT_S = 60


# ---------- WebBridge 客户端 ----------

class WebBridgeError(Exception):
    """webbridge 调用失败(daemon 错误 / 超时 / 协议错)"""


class WebBridge:
    """薄封装 webbridge daemon (HTTP POST /command)"""

    def __init__(self, session: str):
        self.session = session

    def _post(self, action: str, args: dict, timeout: int = HTTP_TIMEOUT_S) -> dict:
        payload = json.dumps({
            "action": action,
            "args": args,
            "session": self.session,
        }).encode("utf-8")
        req = Request(
            WEBBRIDGE_ENDPOINT,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(req, timeout=timeout) as resp:
                body = resp.read()
        except (URLError, TimeoutError) as e:
            raise WebBridgeError(f"daemon 不可达/超时: {e}") from e
        try:
            data = json.loads(body.decode("utf-8"))
        except json.JSONDecodeError as e:
            raise WebBridgeError(f"daemon 返回非 JSON: {body[:200]!r}") from e
        if not data.get("ok"):
            raise WebBridgeError(f"action={action} 失败: {data.get('error')}")
        return data.get("data") or {}

    def navigate(self, url: str) -> dict:
        return self._post("navigate", {
            "url": url,
            "newTab": True,
            "group_title": "Weread Dump",
        })

    def screenshot(self, full_page: bool = False) -> str:
        """返回截图 PNG 路径(daemon 写到 /tmp/kimi-webbridge-screenshots/)"""
        data = self._post("screenshot", {"fullPage": full_page})
        path = data.get("path")
        if not path:
            raise WebBridgeError(f"screenshot 未返回 path: {data}")
        return path

    def evaluate(self, js: str):
        """evaluate 返回值原样转回。type 可能是 string/boolean/number,统一处理."""
        data = self._post("evaluate", {"code": js})
        # webbridge 返回的 value 字段保持原生类型(JSON 解析后的)
        return data.get("value")

    def click_next_page(self) -> bool:
        """点 '下一页' 按钮;返回是否点中"""
        js = r"""
        (function(){
          const btns = [...document.querySelectorAll('button')];
          const next = btns.find(b => (b.textContent || '').includes('下一页'));
          if (!next) return false;
          next.click();
          return true;
        })()
        """
        out = self.evaluate(js)
        return bool(out)

    def is_rate_limited(self) -> bool:
        """检测是否触发反爬限流(weread 显示'加载失败,请点击重试')"""
        js = r"""
        (function(){
          const t = document.body ? document.body.innerText : '';
          return /加载失败|点击重试|网络异常/.test(t);
        })()
        """
        out = self.evaluate(js)
        return bool(out)

    def click_retry(self) -> bool:
        """点击'点击重试'链接(限流时使用);返回是否点中"""
        js = r"""
        (function(){
          // 找包含"重试"的可点击元素
          const candidates = [...document.querySelectorAll('a, span, button, div')];
          const retry = candidates.find(el => {
            const t = (el.textContent || '').trim();
            return /重试|重新加载|重载/.test(t) && el.offsetParent !== null;
          });
          if (!retry) return false;
          retry.click();
          return true;
        })()
        """
        out = self.evaluate(js)
        return bool(out)

    def get_title_parts(self) -> Optional[tuple[str, str, str]]:
        """从 reader 页 title 解析 (书名, 章节, 作者)。
        title 格式: "<书名> - <章节> - <作者> - 微信读书"
        """
        raw = self.evaluate("document.title || ''")
        title = (raw or "").strip()
        if not title:
            return None
        m = re.match(r"^(.+?)\s*-\s*(.+?)\s*-\s*(.+?)\s*-\s*微信读书\s*$", title)
        if m:
            return (m.group(1).strip(), m.group(2).strip(), m.group(3).strip())
        # fallback
        return (title, "未知章节", "未知作者")

    def is_end(self) -> bool:
        """检测页面是否到全书末尾(看到 '全书完' 等)"""
        js = r"""
        (function(){
          const t = document.body ? document.body.innerText : '';
          return /全书完|已读完|全书结束/.test(t);
        })()
        """
        out = self.evaluate(js)
        return bool(out)

    def close_tab(self):
        try:
            self._post("close_tab", {}, timeout=10)
        except Exception as e:
            logger.warning("close_tab 失败: %s", e)


# ---------- OCR ----------

# 截图裁剪区域(去掉顶部 nav + 底部按钮 + 右侧工具栏)
# 截图原始尺寸通常是 1024x593, 正文区域约 (60, 90) - (910, 460)
# right 缩小到 910: 右侧工具栏图标在 ~945+; bottom 460: 上一页/下一页按钮在 478-510
CROP_BOX = (60, 90, 910, 460)

# OCR 后处理: 删除明显的 UI 噪音行
NOISE_PATTERNS = [
    re.compile(r"^.{0,30}[\|｜].{0,5}(首页|我的书架|加入书架|书架).{0,30}$"),
    re.compile(r"^[\s\S]{0,5}(<上-?页|<上一页|下-?页>|下一页>)\s*$"),
]

# 限流检测: weread 反爬触发时页面显示这些
RATE_LIMIT_PATTERNS = [
    re.compile(r"加载失败"),
    re.compile(r"点击重试|点击重斌|重新加载"),
    re.compile(r"网络异常"),
]


def _strip_noise(text: str) -> str:
    """删除 UI 噪音行(导航栏残片 / 翻页按钮)"""
    lines = text.split("\n")
    out = []
    for line in lines:
        s = line.strip()
        if not s:
            out.append(line)
            continue
        is_noise = any(p.search(s) for p in NOISE_PATTERNS)
        if not is_noise:
            out.append(line)
    # 去掉首尾空行
    while out and not out[0].strip():
        out.pop(0)
    while out and not out[-1].strip():
        out.pop()
    return "\n".join(out)


def is_rate_limited_text(text: str) -> bool:
    """OCR 文本是否反映限流状态"""
    return any(p.search(text) for p in RATE_LIMIT_PATTERNS)


def ocr_image(png_path: str, lang: str = "chi_sim", psm: int = 6) -> str:
    """tesseract 单页 OCR。返回文本(可能有错字,需校对)。
    流程: 裁剪正文区域 → 反色(暗主题) → tesseract → 去 UI 噪音。
    """
    img = Image.open(png_path).convert("RGB")
    cropped = img.crop(CROP_BOX)
    inv = ImageOps.invert(cropped)
    prep_path = png_path + ".prep.png"
    inv.save(prep_path)

    try:
        result = subprocess.run(
            ["tesseract", prep_path, "-", "-l", lang, "--psm", str(psm)],
            capture_output=True, text=True, timeout=60,
        )
        if result.returncode != 0:
            logger.warning("tesseract 失败 rc=%d: %s", result.returncode, result.stderr[:200])
            return ""
        text = result.stdout.strip()
        text = re.sub(r"\n{3,}", "\n\n", text)
        text = _strip_noise(text)
        return text
    finally:
        try:
            os.unlink(prep_path)
        except OSError:
            pass


# ---------- 抓取主流程 ----------

@dataclass
class Page:
    """单页抓取结果"""
    page_no: int
    png_path: str  # 截图保存后的最终路径 (origin/<书名>/images/pNNN.png)
    ocr_text: str  # OCR 文本


@dataclass
class Chapter:
    """一章聚合"""
    title: str
    pages: list[Page] = field(default_factory=list)

    def to_markdown(self, book_name: str) -> str:
        """组装 chapter markdown"""
        lines = [f"# {self.title}", ""]
        for p in self.pages:
            if p.page_no > 1 or len(self.pages) > 1:
                # 第二页起 + 多页章节: 先插图再文字
                img_rel = os.path.relpath(p.png_path, start=os.path.dirname(self._md_path(book_name)))
                lines.append(f"![第 {p.page_no} 页]({img_rel})")
                lines.append("")
            lines.append(p.ocr_text)
            lines.append("")
        return "\n".join(lines)

    def _md_path(self, book_name: str) -> str:
        """占位: 实际写文件时由 caller 提供"""
        return ""


@dataclass
class DumpResult:
    book_name: str
    author: str
    chapters: list[Chapter] = field(default_factory=list)
    total_pages: int = 0


def slugify(name: str) -> str:
    """书名/章节名 → 文件名安全"""
    s = re.sub(r"[\\/:*?\"<>|]+", "_", name).strip()
    s = re.sub(r"\s+", " ", s)
    return s[:80] or "未命名"


def fetch_book(
    wb: WebBridge,
    book_url: str,
    out_dir: Path,
    max_pages: int = 200,
    render_wait_s: float = 10.0,
    jitter_s: float = 3.0,
    start_page: int = 1,
) -> DumpResult:
    """主抓取流程: navigate → 翻页 → 截图+OCR → 按章节聚合

    Args:
        render_wait_s: 每页基础等待秒数(模拟人阅读时间)
        jitter_s: 随机延迟上限(0 表示不抖动;实际 sleep = render_wait + uniform(0, jitter))
                  推荐 jitter >= render_wait * 0.2 以避免固定频率被检测
        start_page: 从第 N 页开始抓(跳过前 N-1 页快速翻页)

    终止条件 (按优先级):
      1. wb.is_end() 检测到 '全书完' 等
      2. 连续 3 次截图/OCR/限流 失败
      3. click_next_page 找不到按钮
      4. 达到 max_pages 上限
    """
    def _human_sleep(base: float = None):
        """带 jitter 的人性化延迟。base 默认 render_wait_s"""
        b = base if base is not None else render_wait_s
        actual = b + random.uniform(0, jitter_s) if jitter_s > 0 else b
        time.sleep(actual)

    # 1. navigate
    logger.info("navigate → %s", book_url)
    nav = wb.navigate(book_url)
    if not nav.get("success"):
        raise WebBridgeError(f"navigate 失败: {nav}")
    _human_sleep()

    # 1b. 如果 start_page > 1,翻到目标页(不截图,不 OCR)
    # skip 阶段也带 jitter (2-4s/页),避免密集 click 触发反爬
    if start_page > 1:
        skip = start_page - 1
        logger.info("快速翻页: 跳过前 %d 页 (start_page=%d) — 2-4s/页带 jitter", skip, start_page)
        for _ in range(skip):
            if not wb.click_next_page():
                logger.error("快速翻页中途找不到下一页,放弃")
                wb.close_tab()
                raise WebBridgeError("快速翻页失败")
            time.sleep(2.0 + random.uniform(0, 2.0))
        time.sleep(render_wait_s)  # 落定后再开始正式抓取

    # 2. 解析书名/作者/章节
    title_parts = wb.get_title_parts() or ("未知书名", "未知章节", "未知作者")
    book_name, chapter_name, author = title_parts
    logger.info("书名=%s 当前章节=%s 作者=%s", book_name, chapter_name, author)

    # 3. 准备目录
    book_dir = out_dir / slugify(book_name)
    images_dir = book_dir / "images"
    images_dir.mkdir(parents=True, exist_ok=True)

    # 4. 翻页循环
    chapters: list[Chapter] = []
    current_chapter: Optional[Chapter] = None
    total_pages = 0
    consecutive_failures = 0
    ocr_failures: list[int] = []  # 失败的页码,后续补占位
    early_end = False

    # 进度条 (有 tqdm 用 tqdm,没有退化到简单 print)
    pbar = tqdm(total=max_pages - start_page + 1, desc="抓取进度", unit="页",
                bar_format="{l_bar}{bar}| {n_fmt}/{total_fmt} [{elapsed}<{remaining}]") \
        if tqdm else None

    try:
        for page_no in range(start_page, max_pages + 1):
            # 4a. screenshot
            try:
                src_png = wb.screenshot(full_page=False)
            except WebBridgeError as e:
                logger.warning("page %d screenshot 失败: %s", page_no, e)
                consecutive_failures += 1
                if consecutive_failures >= 3:
                    logger.error("连续 3 次截图失败,终止")
                    break
                continue

            # 4b. 保存到 images/
            dst_png = images_dir / f"p{page_no:03d}.png"
            shutil.copy2(src_png, dst_png)

            # 4c. OCR + 限流检测 + 重试
            ocr_text = ocr_image(src_png)
            rate_limited_retry_count = 0
            while ocr_text and is_rate_limited_text(ocr_text) and rate_limited_retry_count < 3:
                rate_limited_retry_count += 1
                logger.warning("page %d 检测到限流(OCR 命中限流关键词),尝试点击重试 #%d",
                               page_no, rate_limited_retry_count)
                if not wb.click_retry():
                    logger.warning("找不到重试按钮,放弃")
                    break
                time.sleep(3)
                try:
                    src_png = wb.screenshot(full_page=False)
                    shutil.copy2(src_png, dst_png)
                    ocr_text = ocr_image(src_png)
                except WebBridgeError as e:
                    logger.warning("重试 screenshot 失败: %s", e)
                    break

            if not ocr_text:
                logger.warning("page %d OCR 失败/空 → 写入占位符", page_no)
                ocr_failures.append(page_no)
                ocr_text = f"⚠️ [OCR_FAILED: 第 {page_no} 页识别失败,请查看 images/{dst_png.name}]"
                consecutive_failures += 1
                if consecutive_failures >= 3:
                    logger.error("连续 3 次 OCR 失败,终止")
                    break
            elif is_rate_limited_text(ocr_text):
                # 限流重试仍失败 — 退避 backoff,而不是立即终止
                logger.warning("page %d 限流重试 %d 次仍失败 → backoff", page_no, rate_limited_retry_count)
                consecutive_failures += 1
                if consecutive_failures >= 6:  # 6 次连续限流才放弃
                    logger.error("连续 6 次限流,放弃 (建议等 IP 冷却后重跑)")
                    break
                # backoff 策略: 60s → 120s → 240s → 480s (封顶 480s = 8 分钟)
                backoff = min(60 * (2 ** (consecutive_failures - 1)), 480)
                logger.warning("→ backoff 等待 %ds 后重试当前页 (consecutive_failures=%d)",
                               backoff, consecutive_failures)
                time.sleep(backoff)
                # backoff 后重新 OCR 当前页 (重新 screenshot + OCR),不消耗新 page
                try:
                    src_png = wb.screenshot(full_page=False)
                    shutil.copy2(src_png, dst_png)
                    ocr_text = ocr_image(src_png)
                    if ocr_text and not is_rate_limited_text(ocr_text):
                        logger.info("page %d backoff 后成功获取内容", page_no)
                        consecutive_failures = 0  # 成功!重置计数
                        # 仍然写入,继续到下一章逻辑
                    else:
                        # backoff 后仍限流 → 标记 RATE_LIMITED,跳到下一页
                        ocr_text = (f"⚠️ [RATE_LIMITED: 第 {page_no} 页被反爬限流,"
                                    f"重试 {rate_limited_retry_count} 次 + backoff {backoff}s 仍失败,"
                                    f"请查看 images/{dst_png.name}]")
                except WebBridgeError as e:
                    logger.warning("backoff 后 screenshot 失败: %s", e)
                    ocr_text = f"⚠️ [RATE_LIMITED: 第 {page_no} 页 backoff 后 screenshot 失败]"
            else:
                consecutive_failures = 0
            total_pages += 1

            # 4d. 章节切分: 用 document.title 的章节部分
            tp = wb.get_title_parts()
            cur_chapter = (tp[1] if tp else chapter_name) or f"第{page_no}页"
            if current_chapter is None or cur_chapter != current_chapter.title:
                current_chapter = Chapter(title=cur_chapter)
                chapters.append(current_chapter)
                logger.info("page %d → 新章节: %s", page_no, cur_chapter)

            current_chapter.pages.append(Page(
                page_no=page_no,
                png_path=str(dst_png),
                ocr_text=ocr_text,
            ))

            if pbar:
                pbar.update(1)
                pbar.set_postfix_str(f"ch={len(chapters)} last={cur_chapter[:20]}")
            else:
                logger.info("page %d/%d done (chapter=%d)", page_no, max_pages, len(chapters))

            # 4e. 终止检测
            if wb.is_end():
                logger.info("page %d 检测到全书完,停止", page_no)
                early_end = True
                break

            # 4f. 翻下一页
            if not wb.click_next_page():
                logger.warning("page %d 找不到'下一页'按钮,停止", page_no)
                break

            _human_sleep()

    finally:
        wb.close_tab()
        if pbar:
            pbar.close()

    if not early_end and total_pages >= max_pages:
        logger.warning("达到 max-pages=%d 上限,可能未抓完全书", max_pages)

    if ocr_failures:
        logger.warning("OCR 失败页(%d): %s", len(ocr_failures), ocr_failures)

    return DumpResult(
        book_name=book_name,
        author=author,
        chapters=chapters,
        total_pages=total_pages,
    )


# ---------- Markdown 输出 ----------

def write_markdown(result: DumpResult, out_dir: Path) -> Path:
    """按用户要求:每章一个 .md + images/ 在书目录下同级 + 总览 README"""
    book_dir = out_dir / slugify(result.book_name)
    book_dir.mkdir(parents=True, exist_ok=True)
    images_dir = book_dir / "images"
    images_dir.mkdir(exist_ok=True)

    chapter_paths: list[Path] = []
    for idx, ch in enumerate(result.chapters, start=1):
        # 文件名: chapter-NNN-<章名>.md
        fname = f"chapter-{idx:03d}-{slugify(ch.title)}.md"
        cpath = book_dir / fname
        # 组装 md
        lines = [f"# {ch.title}", ""]
        lines.append(f"> 来源: [{result.book_name}]({result.book_name}) · 作者: {result.author}")
        lines.append(f"> 抓取于: {time.strftime('%Y-%m-%d %H:%M:%S')}")
        lines.append(f"> 页数: {len(ch.pages)} (含图片)")
        lines.append("")
        for p in ch.pages:
            # 图片相对路径: 与 chapter 文件同级的 images/
            img_rel = f"images/{Path(p.png_path).name}"
            lines.append(f"![第 {p.page_no} 页]({img_rel})")
            lines.append("")
            lines.append(p.ocr_text)
            lines.append("")
            lines.append("---")
            lines.append("")
        cpath.write_text("\n".join(lines), encoding="utf-8")
        chapter_paths.append(cpath)
        logger.info("write: %s (%d 页)", cpath, len(ch.pages))

    # README.md (总览)
    readme = book_dir / "README.md"
    readme_lines = [
        f"# {result.book_name}",
        "",
        f"- 作者: {result.author}",
        f"- 抓取页数: {result.total_pages}",
        f"- 章节数: {len(result.chapters)}",
        f"- 抓取时间: {time.strftime('%Y-%m-%d %H:%M:%S')}",
        f"- 工具: webbridge + tesseract OCR (准确率约 85-90%,文字错字需校对,图片可对照原图)",
        "",
        "## 目录",
        "",
    ]
    for idx, (ch, cpath) in enumerate(zip(result.chapters, chapter_paths), start=1):
        readme_lines.append(f"{idx}. [{ch.title}]({cpath.name}) ({len(ch.pages)} 页)")
    readme_lines.append("")
    readme.write_text("\n".join(readme_lines), encoding="utf-8")
    logger.info("write: %s", readme)

    return book_dir


# ---------- CLI ----------

def main():
    parser = argparse.ArgumentParser(description="微信读书整本抓取 → markdown (webbridge + OCR)")
    parser.add_argument("--book-url", required=True, help="weread reader URL, 例如 https://weread.qq.com/web/reader/<id>")
    parser.add_argument("--output-dir", default="origin", help="输出根目录,默认 origin/")
    parser.add_argument("--max-pages", type=int, default=200, help="最大翻页数,默认 200 (用 is_end 自动检测提前终止)")
    parser.add_argument("--render-wait", type=float, default=10.0, help="每页基础等待秒数(模拟人阅读),默认 10")
    parser.add_argument("--jitter", type=float, default=3.0, help="随机延迟上限,实际 sleep=base+uniform(0,jitter),默认 3 (给 1-3s 随机抖动)")
    parser.add_argument("--start-page", type=int, default=1, help="从第 N 页开始抓(跳过前 N-1 页快速翻页,适用于 IP 限流恢复后续抓)")
    parser.add_argument("--session", default="shiji-weread-dump", help="webbridge session 名")
    args = parser.parse_args()

    out_dir = Path(args.output_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    wb = WebBridge(session=args.session)
    result = fetch_book(
        wb=wb,
        book_url=args.book_url,
        out_dir=out_dir,
        max_pages=args.max_pages,
        render_wait_s=args.render_wait,
        jitter_s=args.jitter,
        start_page=args.start_page,
    )
    logger.info("抓取完成: %s, %d 页 / %d 章", result.book_name, result.total_pages, len(result.chapters))

    book_dir = write_markdown(result, out_dir)
    print(f"\n✅ 输出目录: {book_dir}")
    print(f"   - {len(result.chapters)} 个 chapter md")
    print(f"   - {result.total_pages} 张截图 → {book_dir / 'images'}")
    print(f"   - README: {book_dir / 'README.md'}")


if __name__ == "__main__":
    main()