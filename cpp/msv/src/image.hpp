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
