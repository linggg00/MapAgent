# MapAgent 常驻模型服务

服务在 AutoDL 的 GPU 上以 BF16 加载 Llama 3 8B Instruct 与 `llama3_cot_v2` LoRA。启动时执行一次预热并在内存合并权重。默认生成使用贪心解码，每次请求最多生成 768 token。服务同时执行一条推理，另可容纳两条等待请求。

AutoDL 使用已有的 PyTorch、Transformers、PEFT、FastAPI 和 Uvicorn 环境。模型与 LoRA 路径可通过 `MAP_AGENT_BASE_MODEL` 和 `MAP_AGENT_ADAPTER` 指定。

在 AutoDL 上将 `model_service.py` 放到 `/root/autodl-tmp/mapagent-web-service` 后启动。

```bash
cd /root/autodl-tmp/mapagent-web-service
nohup /root/miniconda3/bin/python3 model_service.py > service.log 2>&1 < /dev/null &
echo $! > service.pid
```

服务监听 AutoDL 的 `127.0.0.1:8008`。从本机通过 SSH 将本机端口 `8008` 转发到该地址后，MapAgent 的模型地址使用 `http://127.0.0.1:8008/v1`，模型名使用 `llama3_cot_v2`。

```bash
curl http://127.0.0.1:8008/health
curl http://127.0.0.1:8008/v1/models
curl http://127.0.0.1:8008/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"llama3_cot_v2","messages":[{"role":"user","content":"仅回复 OK"}],"temperature":0,"max_tokens":16,"stream":false}'
```

`/health` 返回 `ready: true` 时可以发起推理。聊天接口返回 OpenAI 兼容的单次 JSON 响应。`service.log` 记录模型加载、预热、生成耗时和 token 统计。

## Windows 本机隧道

当前服务器的 SSH 地址为 `ssh -p 34463 root@connect.bjb3.seetacloud.com`。远端模型监听 `127.0.0.1:8008`，本机网站通过 `http://127.0.0.1:8008/v1` 调用模型。

打开项目根目录的 `connect_model.bat`，按提示输入一次 AutoDL SSH 密码并保留窗口。隧道每 15 秒发送一次 SSH 保活。SSH 会话断开后，新请求会重新建立连接，恢复前中断的请求可以重新提交。密码仅保留在当前进程内存中。

隧道使用 `runtime/autodl_known_hosts` 中预先验证的主机密钥。平台更换主机密钥时，请先通过可信渠道核对新密钥，再更新该文件。

在其他 Windows 机器部署隧道时，从项目根目录安装所需库到项目运行目录。以下命令复用当前 Python 已安装的 `cryptography` 和 `cffi`。

```powershell
python -m pip install --target runtime/tunnel_dependencies --no-deps paramiko==4.0.0 bcrypt==4.3.0 PyNaCl==1.5.0 invoke==2.2.0
```
