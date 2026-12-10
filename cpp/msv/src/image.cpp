#include "image.hpp"

#include <cstddef>
#include <cstdint>
#include <filesystem>
#include <system_error>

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
    namespace fs = std::filesystem;

    constexpr int kDesiredChannels = 4;              // 统一要求解码为 4 通道 RGBA
    constexpr int kMaxDimension = 16384;             // 单边分辨率上限（对齐 Direct2D / D3D11 硬件纹理上限）
    constexpr std::int64_t kMaxTotalPixels = 64LL * 1024 * 1024; // 总像素上限 67,108,864（单张 RGBA 内存封顶 256 MiB）

    if (path.empty())
    {
        return Image{};
    }

    // 1. 常规文件校验：使用 u8path 解析 UTF-8 路径，防止 MSVC 按本地窄字符代码页解析导致中文路径失效，
    //    同时采用无异常重载拦截不存在的路径、目录路径或无权限路径
    std::error_code ec;
    const fs::path file_path = fs::u8path(path);
    if (!fs::is_regular_file(file_path, ec) || ec)
    {
        return Image{};
    }

    // 2. 文件头尺寸安全校验：在分配像素内存前先轻量读取文件头，防止超大畸形图片引发 32 位整数乘法溢出或内存耗尽
    int info_w = 0;
    int info_h = 0;
    int info_comp = 0;
    if (stbi_info(path.c_str(), &info_w, &info_h, &info_comp) == 0)
    {
        return Image{};
    }
    if (info_w <= 0 || info_w > kMaxDimension || info_h <= 0 || info_h > kMaxDimension)
    {
        return Image{};
    }
    if (static_cast<std::int64_t>(info_w) * static_cast<std::int64_t>(info_h) > kMaxTotalPixels)
    {
        return Image{};
    }

    // 3. 像素解码
    int width = 0;
    int height = 0;
    int channels_in_file = 0;
    stbi_uc* data = stbi_load(path.c_str(), &width, &height, &channels_in_file, kDesiredChannels);
    if (data == nullptr)
    {
        return Image{};
    }

    // 防御性二次校验：防止文件头尺寸与实际解码尺寸不一致
    if (width <= 0 || width > kMaxDimension || height <= 0 || height > kMaxDimension ||
        static_cast<std::int64_t>(width) * static_cast<std::int64_t>(height) > kMaxTotalPixels)
    {
        stbi_image_free(data);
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
