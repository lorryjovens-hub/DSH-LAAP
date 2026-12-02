# 上传到 GitHub（本机直连 GitHub 不通时）

本机（DSH 手机）到 github.com / api.github.com / 常见镜像全部不通（DNS 解析到 198.18.x 假 IP，连接失败）。
仓库已经在本地初始化并提交（分支 `main`，commit `c18cb9d`）。三条路任选：

## A. 在能联网的电脑上导入（推荐）

1. 把 `dsh-laap-0.4.0.bundle` 拷到电脑；
2. 导入并推送：
   ```bash
   git clone dsh-laap-0.4.0.bundle dsh-laap
   cd dsh-laap
   git remote add origin git@github.com:<你的用户名>/dsh-laap.git
   git push -u origin main
   ```
   或者在 GitHub 上先建空仓库（不要勾 README），再把上面的 origin 换成 https 地址。

## B. 用 zip 直接上传

解压 `dsh-laap-0.4.0.zip`，在 GitHub 新建仓库后把文件拖进去（或 `git init && git add . && git commit` 再 push）。
zip 已排除 `__pycache__`/`.git`。

## C. 手机开代理后在这里推

让代理对 `git` 生效（例如把代理地址告诉 shell），然后：

```bash
cd /root/workspace/dsh-laap
git remote add origin https://<username>:<PAT>@github.com/<username>/dsh-laap.git
git push -u origin main
```

注意：PAT 不要写进任何文档或聊天记录；用完即弃。

## 推送前检查

- 不要把 `~/.laap/` 状态目录、`*.bundle`、PAT 提交进仓库；
- `vendor/laap_kernel/` 是 Apache 2.0 的 vendored 副本，见 `NOTICE`；
- 提交者身份默认是 `LAAP <laap@local>`，需要的话在 push 前 `git commit --amend --author="名字 <邮箱>"` 再推。
