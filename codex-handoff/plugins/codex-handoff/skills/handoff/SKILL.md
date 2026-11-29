---
name: handoff
description: 用户说一键交接、交接新会话或要求把当前工作交给新 Codex 会话时使用。
---
调用 codex_handoff 的 handoff_preview，优先使用宿主当前 thread_id，默认最近 8 轮，合并用户补充备注。
以预览的 task_id 为当前任务标识。若 handoff_exists 为 false，由当前 Codex 会话使用当前上下文和项目证据补齐首份六章，包括仍有效的要求、停止位置、现行决定、必要环境、验证状态和可执行下一步。若 handoff_exists 为 true，先读取 handoff_path 指向的现有文件，再用本轮证据更新同一份六章。已解决的阻塞和过时的下一步从当前正文移除。无法确认的事实写明待核对。
调用 handoff_execute，传入同一 thread_id、target_title 和校订后的完整 handoff_markdown。工具先在来源会话保存该任务的 handoff.md，保存成功后才创建新会话并投递读取指令。
返回新线程标题、codex://threads/<id> 链接与 handoff_path，并按 delivery_confirmed 分别说明已送达或已入队。
有 archive_message 时一并告知用户原会话的归档安排。
如果线程已创建但 queued 为 false，返回该线程链接及投递状态，让用户核查此线程后继续，避免重复创建。
