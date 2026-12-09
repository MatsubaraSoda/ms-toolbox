#pragma once

#include <cstdint>
#include <string>
#include <vector>

struct Image
{
    int width = 0;
    int height = 0;
    std::vector<std::uint8_t> pixels;
};

Image make_solid_image(
    int width,
    int height,
    std::uint8_t r,
    std::uint8_t g,
    std::uint8_t b,
    std::uint8_t a);

Image load_image(const std::string& path);

// 扫描指定文件夹（不含子文件夹）下所有受支持的图片文件，按文件名升序返回 UTF-8 路径列表
std::vector<std::string> load_image_folder(const std::string& folder_path);
