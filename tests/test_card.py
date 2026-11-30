from io import BytesIO

import httpx
import pytest
from PIL import Image, ImageChops, ImageDraw


@pytest.fixture
def render():
    from xducraft_bilibili.card import render_card
    return render_card


def video(**overrides):
    from xducraft_bilibili.models import Video

    return Video(**{
        "bvid": "BV1xx411c7mD",
        "title": "Video title",
        "published_at": 1700000000,
        "cover": "",
        "duration": 185,
        "author": "Uploader",
        **overrides,
    })


def png(image):
    with BytesIO() as data:
        image.save(data, format="PNG")
        return data.getvalue()


def has_ink(image, box):
    with image.crop(box).convert("RGB") as patch, Image.new("RGB", patch.size, "white") as white:
        return ImageChops.difference(patch, white).getbbox() is not None


async def test_chinese_title_renders_with_the_bundled_font(render):
    async with httpx.AsyncClient() as client:
        output = await render(client, video(title="中秋"))

    with Image.open(BytesIO(output)) as image:
        assert has_ink(image, (10, 200, 40, 240))
        assert has_ink(image, (40, 200, 70, 240))
        with image.crop((10, 200, 40, 240)).convert("RGB") as first, \
                image.crop((40, 200, 70, 240)).convert("RGB") as second:
            assert ImageChops.difference(first, second).getbbox() is not None


async def test_description_contains_a_color_emoji(render):
    async with httpx.AsyncClient() as client:
        output = await render(client, video(description="😀"))

    with Image.open(BytesIO(output)) as image:
        with image.crop((25, 200, 55, 230)).convert("RGB") as glyph:
            assert any(r > g > b for r, g, b in glyph.getdata())


async def test_video_card_keeps_original_geometry_and_decoration(render):
    face = Image.new("RGB", (100, 100), (32, 88, 150))
    pendant = Image.new("RGBA", (170, 170))
    ImageDraw.Draw(pendant).rectangle((20, 20, 31, 31), fill=(245, 180, 40, 255))
    cover = Image.new("RGB", (480, 270), (201, 164, 115))
    assets = {"/face.png": png(face), "/cover.png@480w.webp": png(cover), "/pendant.png": png(pendant)}

    def cdn(request):
        assert "authorization" not in request.headers
        assert "cookie" not in request.headers
        if request.url.path.startswith("/cover.png"):
            assert request.url.params["cache"] == "1"
        return httpx.Response(200, content=assets[request.url.path])

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(cdn),
        headers={"Authorization": "Bearer would-leak", "Cookie": "SESSDATA=would-leak"},
    ) as client:
        output = await render(client, video(
            avatar="//i0.hdslb.com/face.png",
            cover="https://archive.biliimg.com/cover.png?cache=1",
            pendant="https://i2.hdslb.com/pendant.png",
            description="First line 😀\nSecond line",
            official=1,
        ))

    with Image.open(BytesIO(output)) as image:
        assert image.size == (740, 843)
        assert image.getpixel((0, 0))[3] == 0
        assert image.getpixel((50, 50)) == (255, 255, 255, 255)
        assert image.getpixel((75, 75)) == (32, 88, 150, 255)
        assert image.getpixel((38, 38)) == (245, 180, 40, 255)
        assert has_ink(image, (190, 60, 375, 105))
        assert has_ink(image, (25, 200, 300, 240))
        assert has_ink(image, (25, 250, 300, 290))
        assert image.getpixel((50, 310))[:3] == (201, 164, 115)
        assert image.getpixel((400, 675))[0] < 201  # cover darkens under the original bottom mask
        assert has_ink(image, (10, 703, 300, 743))  # title is below the cover
        assert has_ink(image, (400, 768, 715, 805))


@pytest.mark.parametrize("url", [
    "https://archive.biliimg.com.attacker.test/face.png",
    "http://i0.hdslb.com/face.png",
    "https://i0.hdslb.com.attacker.test/face.png",
    "https://evilhdslb.com/face.png",
    "https://i0.hdslb.com:8080/face.png",
    "https://creds@i0.hdslb.com/face.png",
])
async def test_card_does_not_request_urls_outside_https_cdn(render, url):
    def outside_cdn(request):
        pytest.fail(f"unexpected image request: {request.url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(outside_cdn)) as client:
        output = await render(client, video(avatar=url, cover=url, pendant=url))

    with Image.open(BytesIO(output)) as image:
        assert has_ink(image, (10, 200, 300, 240))  # title still renders without images


async def test_redirect_oversized_and_corrupt_images_degrade_independently(render):
    class Oversized(httpx.AsyncByteStream):
        consumed = 0

        async def __aiter__(self):
            chunk = bytes(1024 * 1024)
            for _ in range(10):
                self.consumed += 1
                yield chunk

    oversized = Oversized()

    def cdn(request):
        if request.url.path == "/face.png":
            return httpx.Response(302, headers={"location": "https://example.test/redirect"})
        if request.url.path == "/cover.png@480w.webp":
            return httpx.Response(200, stream=oversized)
        if request.url.path == "/pendant.png":
            return httpx.Response(200, content=b"not an image")
        pytest.fail(f"image redirect followed: {request.url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(cdn), follow_redirects=True) as client:
        output = await render(client, video(
            avatar="https://i0.hdslb.com/face.png",
            cover="https://i1.hdslb.com/cover.png",
            pendant="https://i2.hdslb.com/pendant.png",
        ))

    assert oversized.consumed < 10
    with Image.open(BytesIO(output)) as image:
        assert image.size == (740, 340)
        assert not has_ink(image, (45, 45, 155, 155))
        assert has_ink(image, (10, 200, 300, 240))
