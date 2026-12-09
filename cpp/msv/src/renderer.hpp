#pragma once

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif

#include "image.hpp"

#include <windows.h>

// 1. 数据准备：将通用的 RGBA 图像转换为 GDI 原生支持的 BGRA 像素格式
Image make_bgra_image(Image rgba_image);

// 2. 1:1 模式渲染：按物理像素 1:1 原样绘制到 HDC 画布上
void render_1to1(HDC hdc, const Image& bgra_image);

// 3. Contain 模式渲染：保持原始宽高比完整居中缩放绘制，四周铺不满的区域填充白色
void render_contain(HDC hdc, const Image& bgra_image, int view_width, int view_height);
