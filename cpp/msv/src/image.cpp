#include "image.hpp"

#include <algorithm>
#include <cctype>
#include <cstddef>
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

static bool is_supported_image_ext(std::string ext)
{
    // 统一转为小写再匹配，兼容 .PNG / .JPG 等大写后缀
    // 注意：std::tolower 参数必须先转为 unsigned char，避免遇到非 ASCII 负值字节触发未定义行为
    for (char& ch : ext)
    {
        ch = static_cast<char>(std::tolower(static_cast<unsigned char>(ch)));
    }

    return ext == ".png" || ext == ".jpg" || ext == ".jpeg" || ext == ".bmp" ||
           ext == ".gif" || ext == ".tga" || ext == ".psd" || ext == ".hdr";
}

std::vector<std::string> load_image_folder(const std::string& folder_path)
{
    namespace fs = std::filesystem;

    // 使用 u8path 解析 UTF-8 字符串，确保 Windows 下中文目录路径不会乱码
    // 传入 error_code 重载，避免路径非法或无访问权限时直接抛出异常导致程序崩溃
    std::error_code ec;
    const fs::path dir_path = fs::u8path(folder_path);
    if (!fs::exists(dir_path, ec) || !fs::is_directory(dir_path, ec))
    {
        return {};
    }

    // directory_iterator 仅遍历当前层级，不会递归进入子文件夹
    std::vector<fs::path> matched_files;
    for (const fs::directory_entry& entry : fs::directory_iterator(dir_path, ec))
    {
        if (ec)
        {
            break;
        }

        std::error_code entry_ec;
        if (!entry.is_regular_file(entry_ec))
        {
            continue;
        }

        if (is_supported_image_ext(entry.path().extension().u8string()))
        {
            matched_files.push_back(entry.path());
        }
    }

    // 按纯文件名（UTF-8 字典序）升序排序
    std::sort(
        matched_files.begin(),
        matched_files.end(),
        [](const fs::path& a, const fs::path& b)
        {
            return a.filename().u8string() < b.filename().u8string();
        });

    std::vector<std::string> result;
    result.reserve(matched_files.size());
    for (const fs::path& p : matched_files)
    {
        result.push_back(p.u8string());
    }

    return result;
}
