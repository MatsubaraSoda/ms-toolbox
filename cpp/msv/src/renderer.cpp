#include "renderer.hpp"

#include <algorithm> // for std::min, std::clamp
#include <cstddef>   // for std::size_t
#include <utility>   // for std::swap

// 构造描述 32 位 BGRA 内存像素格式的 BITMAPINFO（供 SetDIBitsToDevice 与 StretchDIBits 共用）
static BITMAPINFO make_top_down_bmi(const Image& bgra_image)
{
    BITMAPINFO bmi = {};
    bmi.bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
    bmi.bmiHeader.biWidth = bgra_image.width;
    bmi.bmiHeader.biHeight = -bgra_image.height; // 【关键点】：高度设为负数，表示数据是从上到下 (Top-Down) 排列的
    bmi.bmiHeader.biPlanes = 1;
    bmi.bmiHeader.biBitCount = 32;               // 每个像素 32 位 (4 字节)
    bmi.bmiHeader.biCompression = BI_RGB;        // 无压缩格式
    return bmi;
}

Image make_bgra_image(Image rgba_image)
{
    for (std::size_t i = 0; i + 3 < rgba_image.pixels.size(); i += 4)
    {
        // 交换 R (idx + 0) 和 B (idx + 2)
        std::swap(rgba_image.pixels[i + 0], rgba_image.pixels[i + 2]);
    }
    return rgba_image;
}

void render_1to1(HDC hdc, const Image& bgra_image)
{
    if (bgra_image.width <= 0 || bgra_image.height <= 0 || bgra_image.pixels.empty())
    {
        return;
    }

    const BITMAPINFO bmi = make_top_down_bmi(bgra_image);

    // 直接将内存中的 BGRA 字节数组按物理像素 1:1 渲染到 HDC 上（不做任何插值缩放）
    SetDIBitsToDevice(
        hdc,
        0, 0,                                  // 目标画布的起始坐标 (x, y)
        bgra_image.width,                      // 渲染宽度
        bgra_image.height,                     // 渲染高度
        0, 0,                                  // 源图像的起始坐标 (x, y)
        0,                                     // 起始扫描线
        bgra_image.height,                     // 扫描线数量
        bgra_image.pixels.data(),              // 【核心】：指向像素内存的指针
        &bmi,                                  // 像素格式描述
        DIB_RGB_COLORS                         // 使用直接的 RGB 颜色值
    );
}

void render_contain(HDC hdc, const Image& bgra_image, int view_width, int view_height)
{
    if (bgra_image.width <= 0 || bgra_image.height <= 0 || bgra_image.pixels.empty())
    {
        return;
    }
    if (view_width <= 0 || view_height <= 0)
    {
        return;
    }

    // 1. 取水平与垂直缩放比例的较小值，确保整张图片内容 100% 可见且保持原始宽高比
    const double scale_x = static_cast<double>(view_width) / bgra_image.width;
    const double scale_y = static_cast<double>(view_height) / bgra_image.height;
    const double scale = std::min(scale_x, scale_y);

    const int draw_w = std::clamp(static_cast<int>(bgra_image.width * scale + 0.5), 1, view_width);
    const int draw_h = std::clamp(static_cast<int>(bgra_image.height * scale + 0.5), 1, view_height);
    const int draw_x = (view_width - draw_w) / 2;
    const int draw_y = (view_height - draw_h) / 2;

    // 2. 仅填充图片四周的留白边条（避免先整屏刷白再画图造成画面闪烁）
    HBRUSH white_brush = static_cast<HBRUSH>(GetStockObject(WHITE_BRUSH));
    if (draw_y > 0)
    {
        RECT top_bar = { 0, 0, view_width, draw_y };
        FillRect(hdc, &top_bar, white_brush);
    }
    if (draw_y + draw_h < view_height)
    {
        RECT bottom_bar = { 0, draw_y + draw_h, view_width, view_height };
        FillRect(hdc, &bottom_bar, white_brush);
    }
    if (draw_x > 0)
    {
        RECT left_bar = { 0, draw_y, draw_x, draw_y + draw_h };
        FillRect(hdc, &left_bar, white_brush);
    }
    if (draw_x + draw_w < view_width)
    {
        RECT right_bar = { draw_x + draw_w, draw_y, view_width, draw_y + draw_h };
        FillRect(hdc, &right_bar, white_brush);
    }

    // 3. 开启 HALFTONE 高质量插值缩放模式（MSDN 规定设置后需配合 SetBrushOrgEx 重置原点）
    SetStretchBltMode(hdc, HALFTONE);
    SetBrushOrgEx(hdc, 0, 0, nullptr);

    const BITMAPINFO bmi = make_top_down_bmi(bgra_image);

    StretchDIBits(
        hdc,
        draw_x, draw_y,                        // 目标画布中的居中起始坐标
        draw_w, draw_h,                        // 等比缩放后的目标宽高
        0, 0,                                  // 源图像起始坐标
        bgra_image.width,                      // 源图像完整宽度
        bgra_image.height,                     // 源图像完整高度
        bgra_image.pixels.data(),
        &bmi,
        DIB_RGB_COLORS,
        SRCCOPY
    );
}
