from dataclasses import dataclass


@dataclass(frozen=True)
class Video:
    bvid: str
    title: str
    published_at: int
    cover: str
    duration: int
    author: str
    avatar: str = ""
    description: str = ""
    pendant: str = ""
    official: int = -1
    vip: bool = False

    @property
    def url(self) -> str:
        return f"https://www.bilibili.com/video/{self.bvid}"
