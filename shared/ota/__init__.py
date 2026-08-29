"""OTA 共享层：TripSim Hub 客户端 + 错误码映射 + 城市码归一化。

供 worker agent（flight/train/hotel）与 ota-coordinator 共用。
worker 容器只 COPY shared/，因此所有跨服务复用逻辑必须放本目录（不能依赖 app/services/ota/）。
"""
