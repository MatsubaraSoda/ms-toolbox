#pragma once

#include "image.hpp"

#include <string>
#include <vector>

int show_window(const Image& image);
int show_window(const std::vector<std::string>& image_paths);
