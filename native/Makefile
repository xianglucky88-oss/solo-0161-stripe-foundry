CC = gcc
CXX = g++
CFLAGS ?= -O2 -std=c99 -Wall -Wextra -Wpedantic
CPPFLAGS += -Iinclude
BUILD := build

LIB := $(BUILD)/libsfwindows.so
OBJS := $(BUILD)/sf_windows.o $(BUILD)/sha256.o

.PHONY: all test clean

all: $(LIB)

$(BUILD):
	mkdir -p $(BUILD)

$(BUILD)/%.o: src/%.c src/sha256.h include/sf_windows.h | $(BUILD)
	$(CC) $(CPPFLAGS) $(CFLAGS) -fPIC -c $< -o $@

$(LIB): $(OBJS)
	$(CC) -shared -o $@ $(OBJS)

$(BUILD)/test_sf: tests/test_sf.c $(LIB) include/sf_windows.h | $(BUILD)
	$(CC) $(CPPFLAGS) $(CFLAGS) tests/test_sf.c -o $@ -L$(BUILD) -lsfwindows -Wl,-rpath,$(abspath $(BUILD))

$(BUILD)/smoke_cpp: tests/smoke.cpp $(LIB) include/sf_windows.h | $(BUILD)
	$(CXX) $(CPPFLAGS) -O2 -std=c++17 -Wall -Wextra tests/smoke.cpp -o $@ -L$(BUILD) -lsfwindows -Wl,-rpath,$(abspath $(BUILD))

test: $(BUILD)/test_sf $(BUILD)/smoke_cpp
	$(BUILD)/test_sf
	$(BUILD)/smoke_cpp

clean:
	rm -rf $(BUILD)
