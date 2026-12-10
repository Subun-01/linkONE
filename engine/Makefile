CXX      ?= g++
CXXFLAGS ?= -std=c++17 -O2 -Wall -Wextra -Wpedantic

engined: engined.cpp protocol.h
	$(CXX) $(CXXFLAGS) -o $@ engined.cpp

.PHONY: clean
clean:
	rm -f engined
