# 维护与发布

- 对会改变 Skill 指导、调用方式或执行行为的改动，在同一提交更新 `CHANGELOG.md`。写明用户可见的变化、修复的问题，以及实际验证范围。
- 发布到 `main` 时，同步 `SKILL.md` 的 `metadata.version` 和标题、README 标题、`agents/openai.yaml` 的显示名，以及更新日志的版本标题。调用名用 `$multi-model-teamwork`。兼容修复递增补丁位，新增能力或调用方式变化递增次版本位。正式发布用同版本的 `vX.Y.Z` Git 标签指向发布提交。
- 发布前运行 `python -m unittest discover -s tests`，校验 Skill，检查版本号与标签一致。发布后核对 GitHub 上的 `main` 与标签。历史版本继续由各自的标签保存。
