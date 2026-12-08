# agent/runtime/ — 智能体运行时（阶段 4）

`pi/` 是 **Pi CLI 运行时的装配产物，不入库**（见 `.gitignore`）。它由 `python agent/scripts/migrate_stage4.py` 从 `thirdparty/pi` 生成。

## 为什么是「装配」而不是整目录复制

| 事实 | 影响 |
|---|---|
| `thirdparty/pi` 约 306 MB，其中 `node_modules` 约 250 MB | 整目录复制会占双份磁盘 |
| 主仓库已跟踪 3317 个 pi 文件 | 再复制一份会让公开仓库体积翻倍 |
| `node_modules/@earendil-works/*` 是指向旧 `packages/*` 的 Junction | 直接复制会让「新 runtime」实际仍加载旧目录代码 |

装配脚本的处理：

- 真实复制根 `package.json`、`package-lock.json`、各包 `package.json` 与 `dist/`（约 18 MB / 2137 文件）；
- `node_modules` 默认用 Junction 复用旧目录（零复制），但 **workspace 包 `@earendil-works/*` 重新绑定到新目录的 `packages/*`**，保证代码真正切换；
- `--deps copy` 会把第三方依赖实体复制过来，供阶段 5 删除 `thirdparty/pi` 之前使用。

## 命令

```bash
python agent/scripts/migrate_stage4.py --dry-run          # 预览，不写盘
python agent/scripts/migrate_stage4.py                    # 装配（默认 junction，秒级）
python agent/scripts/migrate_stage4.py --deps copy        # 完全独立副本（约 250MB）
python agent/scripts/migrate_stage4.py --clean            # 移除装配产物，回退旧 runtime
```

装配后 `agent/runtime/pi/runtime.json` 记录来源、版本、模式与时间戳。当前 vendored 版本为 **0.84.1**（`thirdparty/pi/packages/coding-agent/package.json`），文档里出现过的 v1.5.2 只是早期升级目标，未实施。

## 回退与兼容

- `resolve("runtime")` / `runtime_root()`：新目录存在则用新目录，否则自动回退 `thirdparty/pi`。**新克隆/分发包未执行装配也能正常运行**。
- `VLF_AGENT_RUNTIME=legacy`：只把运行时强制回退到旧目录。
- `VLF_AGENT_ASSETS=legacy`：全部 Agent 资产（含 runtime）回退到阶段 1 之前的旧路径。
- `thirdparty/pi` 完整保留，阶段 5 才决定是否删除。

## 重建上游后

`build-pi.bat` / `thirdparty/install_thirdparty.py` 仍然针对源头 `thirdparty/pi` 执行 `npm install` / `npm run build`；改完源头请重跑 `migrate_stage4.py` 同步 dist。不要直接编辑 `agent/runtime/pi/` 里的文件，重跑装配会覆盖它们。
