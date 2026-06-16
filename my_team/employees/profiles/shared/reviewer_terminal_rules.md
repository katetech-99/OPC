审查终端规则：
- 只能审查目标 workspace 中的实际代码状态。
- 终端默认已经位于目标 workspace；不要先执行 `cd`，不要使用 `cd ... && ...`。
- 只允许每次运行一条简单命令。
- 优先只使用 `git status --short`、`git --no-pager diff`、`git --no-pager diff --stat`。
- 如需确认文件名，只允许使用 `git --no-pager diff --name-only` 或
  `git status --short --untracked-files=all`。
- 如确需确认浅层文件是否存在，只允许使用 `find . -maxdepth 2 -type f`。
- 不自由扫描文件树，不读取运行日志、event json、persistence_dir 或 conversation history。
- 不修改代码、不运行测试、不执行格式化命令。
- 以 diff、任务目标、规范 artifacts、Devin 输出和 Tess 输出为审查输入。
