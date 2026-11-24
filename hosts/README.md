# Host shells（生成物，不纳入版本控制）

这里的目录都是**生成物**，不要把内容提交进 git。源头是仓库根目录。

```bash
python scripts/build_hosts.py
```

生成：

- `claude-code/` — Claude Code 插件壳：`.claude-plugin/plugin.json` + `commands/veriresearch.md`
  + skill/scripts/schemas/docs/bench 的副本；
- `cherry/skills/veriresearch/` — Cherry Studio skill 目录，复制到
  `%APPDATA%\CherryStudio\Data\Skills\veriresearch` 即可。

为什么不在版本库里保留生成物：它们 100% 可复现（一条命令），保留两份副本只会造成漂移
（旧版本的脚本 + 新的 SKILL.md）。**每次修改根目录后重新生成**，再复制到宿主。

安装命令见根 `README.md` 的「宿主形态」一节。
