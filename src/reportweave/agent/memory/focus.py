"""按原始交付顺序定位角色。权限过滤只决定能否读取，不改变角色的指向。"""
import re

from .session import SessionTurn

PREVIOUS_YEAR = re.compile(r"(?:那|那么)?(?:上一年|前一年)(?:呢)?[？?。]?")


def recent_focus(snapshot, available, allowed):
    """只在连续窗口中找最后一个财务位置。遇到不可用位置即停，不越过缺口选旧主线。"""
    expected = None
    for row in reversed(snapshot):
        meta = row.memory
        if not meta or (expected is not None and meta.number != expected):
            return None, "missing"
        expected = meta.number - 1
        # 只检查有无财务交付。原文、维度和轮号一律从授权视图获取。
        if meta.focus or meta.targets or meta.single_fact:
            if row.run_id in available:
                return available[row.run_id], None
            event = meta.event
            if (row.run_id in allowed and event and row.run_id in event.expired
                    and (event.transition == "temporary" or event.scope == "turn")):
                return None, "temporary"
            return None, "missing"
    return None, "missing" if expected else None


def requested_roles(question):
    """限定自动选史范围，不提取公司或业务值。不明确的指令仍由 QU 和历史工具消解。"""
    main = any(x in question for x in ("主线", "主任务"))
    recent = any(x in question for x in ("刚才", "刚查", "刚换算", "刚说", "上一个", "上面", "上一笔"))
    joint = any(x in question for x in ("两家", "两边", "它们", "各自", "对比", "分别"))
    if joint or (main and recent):
        return {"main", "recent"}
    if main or (not recent and any(x in question for x in ("原来", "回到", "接着", "继续"))):
        return {"main"}
    if recent or re.search(r"上年|上一年|前一年|[这那](?:家|笔|个)|同一|它", question):
        return {"recent"}
    return set()


class FocusSelection:
    """请求级的授权来源。None 表示沿用常规召回，空集合表示只保留约定和点名回读。"""

    def __init__(self, snapshot, available, lifecycle):
        self.roles: dict[str, SessionTurn] = {}
        main = available.get(lifecycle.state.sources.get("entities"))
        if main:
            self.roles["main"] = main
        recent, self.gap = recent_focus(snapshot, available, lifecycle.allowed)
        if recent:
            self.roles["recent"] = recent
        self.requested = None
        self.unresolved = False
        self.confirm_main = False

    def select(self, question, number, independent):
        """只控制自动选史与目录可见范围，不改变原始轮号或任何来源的权限。"""
        self.requested, self.unresolved, self.confirm_main = None, False, False
        if number is not None:
            self.requested = set()
        elif not independent:
            roles = requested_roles(question)
            if roles == {"recent"} and "main" in self.roles:
                explicit = PREVIOUS_YEAR.fullmatch(question) or re.search("刚查|刚换算|上一笔|刚才[这那][家笔]", question)
                primary = self.roles["main"]
                fact = primary.memory.single_fact
                # “那家”可能修饰主线也可能修饰插问，不能凭一个代词排除仍有效的候选。
                if self.gap == "temporary" and (not explicit or (fact and fact[2] and fact[2] in question)):
                    # 仅对仍有权限的临时插问允许核对主线，绝不把主线挂到 recent。
                    self.confirm_main = True
                    roles = {"main"}
                elif not explicit and "recent" in self.roles and primary.run_id != self.roles["recent"].run_id:
                    roles = {"main", "recent"}
            # 无可确认的最近来源时，也不能借相似度把简短省略问自动接到旧对象上。
            if not roles and self.gap:
                roles = {"recent"}
            if roles:
                self.unresolved = not roles.issubset(self.roles)
                self.requested = roles if not self.unresolved else set()

    def ids(self):
        """按角色顺序去重，保留原始提交轮号。"""
        return list(dict.fromkeys(t.run_id for key, t in self.roles.items() if key in self.requested))
