"""OTA 业务层入口。

设计原则：
- 所有 service 单例延迟到首次使用时构造，避免循环依赖
- preview/confirm 缓存使用单实例内存（_pending dict），与 business_trip_service 一致
"""