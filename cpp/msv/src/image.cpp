#include "image.hpp"

#include <cstddef>

Image make_solid_image(
    int width,
    int height,
    std::uint8_t r,
    std::uint8_t g,
    std::uint8_t b,
    std::uint8_t a)
{
    constexpr std::size_t kRgbaChannels = 4;

    Image image;
    image.width = width;
    image.height = height;
    image.pixels.resize(
        static_cast<std::size_t>(width) * static_cast<std::size_t>(height) * kRgbaChannels);

    for (int i = 0; i < height; ++i)
    {
        for (int j = 0; j < width; ++j)
        {
            const std::size_t idx =
                (static_cast<std::size_t>(i) * static_cast<std::size_t>(width) +
                 static_cast<std::size_t>(j)) *
                kRgbaChannels;
            image.pixels[idx + 0] = r;
            image.pixels[idx + 1] = g;
            image.pixels[idx + 2] = b;
            image.pixels[idx + 3] = a;
        }
    }

    return image;
}
