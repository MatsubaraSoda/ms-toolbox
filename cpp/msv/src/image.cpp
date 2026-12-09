#include "image.hpp"

#include <cstddef>

// 开启 stb_image 对 Windows UTF-8 中文路径的支持（非 Windows 平台下会自动忽略）
#define STBI_WINDOWS_UTF8
// 告诉 stb_image.h：在当前这一个 .cpp 文件中展开真正的函数实现代码
#define STB_IMAGE_IMPLEMENTATION
#include "stb_image.h"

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

Image load_image(const std::string& path)
{
    constexpr int kDesiredChannels = 4; // 无论原图是几通道，统一要求转换为 4 通道 RGBA

    int width = 0;
    int height = 0;
    int channels_in_file = 0;

    stbi_uc* data = stbi_load(path.c_str(), &width, &height, &channels_in_file, kDesiredChannels);
    if (data == nullptr)
    {
        // 加载失败（例如路径不存在或格式不支持），返回空的 Image
        return Image{};
    }

    const std::size_t byte_count =
        static_cast<std::size_t>(width) * static_cast<std::size_t>(height) *
        static_cast<std::size_t>(kDesiredChannels);

    Image image;
    image.width = width;
    image.height = height;
    // 将 stb_image 解码出的连续内存拷贝到 std::vector 中托管
    image.pixels.assign(data, data + byte_count);

    // 必须释放 stb_image 内部用 malloc 分配的原始内存，防止内存泄漏
    stbi_image_free(data);

    return image;
}
