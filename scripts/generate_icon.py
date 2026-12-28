"""사례 맥락 기록실 데스크톱 아이콘(desktop/icon.ico, icon.png)을 생성한다."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DESKTOP_DIR = PROJECT_ROOT / "desktop"


def draw_icon(size: int = 512) -> Image.Image:
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)

    pad = int(size * 0.06)
    radius = int(size * 0.22)
    # 딥 포레스트 그린 배경 (#2f6855) + 아래쪽 그림자 테두리 (#245343)
    draw.rounded_rectangle(
        (pad, pad, size - pad, size - pad),
        radius=radius,
        fill=(47, 104, 85, 255),
        outline=(36, 83, 67, 255),
        width=max(2, size // 64),
    )

    # 뒤쪽 서류 카드 (민트 종이 #ddeae5)
    back_x0 = int(size * 0.26)
    back_y0 = int(size * 0.17)
    back_x1 = int(size * 0.78)
    back_y1 = int(size * 0.76)
    draw.rounded_rectangle(
        (back_x0, back_y0, back_x1, back_y1),
        radius=int(size * 0.07),
        fill=(221, 234, 229, 255),
    )

    # 앞쪽 서류 카드 (따뜻한 종이 #f7faf8)
    front_x0 = int(size * 0.20)
    front_y0 = int(size * 0.24)
    front_x1 = int(size * 0.73)
    front_y1 = int(size * 0.83)
    draw.rounded_rectangle(
        (front_x0, front_y0, front_x1, front_y1),
        radius=int(size * 0.07),
        fill=(247, 250, 248, 255),
        outline=(200, 213, 209, 255),
        width=max(2, size // 128),
    )

    # 카드 안 맥락 연결선 & 포인트 원
    dot_r = int(size * 0.036)
    line_h = max(4, int(size * 0.042))
    rows = [
        (0.37, 0.44, (47, 104, 85, 255), (23, 50, 58, 255)),
        (0.51, 0.36, (167, 99, 24, 255), (94, 113, 110, 255)),
        (0.65, 0.41, (49, 95, 120, 255), (94, 113, 110, 255)),
    ]
    cx = int(size * 0.31)
    # 세로 연결선 (누적 맥락의 흐름)
    draw.line(
        [(cx, int(size * 0.37)), (cx, int(size * 0.65))],
        fill=(200, 213, 209, 255),
        width=max(3, size // 42),
    )
    for y_ratio, width_ratio, dot_color, bar_color in rows:
        cy = int(size * y_ratio)
        draw.ellipse(
            (cx - dot_r, cy - dot_r, cx + dot_r, cy + dot_r),
            fill=dot_color,
        )
        bar_x0 = int(size * 0.39)
        bar_x1 = min(int(size * 0.66), bar_x0 + int(size * width_ratio * 0.62))
        draw.rounded_rectangle(
            (bar_x0, cy - line_h // 2, bar_x1, cy + line_h // 2),
            radius=line_h // 2,
            fill=bar_color,
        )

    return image


def main() -> None:
    DESKTOP_DIR.mkdir(parents=True, exist_ok=True)
    icon = draw_icon(512)
    icon.save(DESKTOP_DIR / "icon.png", format="PNG")
    icon.save(
        DESKTOP_DIR / "icon.ico",
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    print(f"아이콘 생성 완료: {DESKTOP_DIR / 'icon.ico'}")


if __name__ == "__main__":
    main()
