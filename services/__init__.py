"""Agent 服务包（按 agent 拆服务）。

包含 worker agent（flight / train / hotel）、planner-agent、ota-coordinator。
每个子目录是独立可部署的 Python 包，含自己的 main.py 与 Dockerfile。
"""