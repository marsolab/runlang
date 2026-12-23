#include "../run_vmem.h"
#include "test_framework.h"

#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#ifdef __APPLE__
#include <mach/mach.h>
#include <mach/mach_vm.h>
#elif defined(_WIN32)
#include <windows.h>
#endif

static void test_vmem_alloc_free(void) {
    void *p = run_vmem_alloc(4096);
    RUN_ASSERT(p != NULL);
    /* Write to the memory to verify it's accessible */
    memset(p, 0xAB, 4096);
    run_vmem_free(p, 4096);
}

static void test_vmem_reserve_protect(void) {
    size_t size = (size_t)64 * 1024;
    void *p = run_vmem_reserve(size);
    RUN_ASSERT(p != NULL);
    /* Memory should be reserved but not accessible.
     * Commit the first page */
    run_vmem_protect(p, 4096, RUN_VMEM_READWRITE);
    memset(p, 0xCD, 4096);
    run_vmem_free(p, size);
}

static void test_vmem_read_only(void) {
    size_t size = run_vmem_page_size();
    unsigned char *p = run_vmem_alloc(size);
    RUN_ASSERT(p != NULL);
    p[0] = 42;
    run_vmem_protect(p, size, RUN_VMEM_READ);
    RUN_ASSERT_EQ(p[0], 42);
#ifdef __APPLE__
    mach_vm_address_t addr = (uintptr_t)p;
    mach_vm_size_t len = 0;
    mach_port_t port = MACH_PORT_NULL;
    vm_region_basic_info_data_64_t info;
    mach_msg_type_number_t count = VM_REGION_BASIC_INFO_COUNT_64;
    kern_return_t rc = mach_vm_region(mach_task_self(), &addr, &len, VM_REGION_BASIC_INFO_64,
                                      (vm_region_info_t)&info, &count, &port);
    if (port != MACH_PORT_NULL)
        mach_port_deallocate(mach_task_self(), port);
    RUN_ASSERT_EQ(rc, KERN_SUCCESS);
    RUN_ASSERT_EQ(info.protection & (VM_PROT_READ | VM_PROT_WRITE), VM_PROT_READ);
#elif defined(_WIN32)
    MEMORY_BASIC_INFORMATION info;
    RUN_ASSERT(VirtualQuery(p, &info, sizeof(info)) != 0);
    RUN_ASSERT_EQ(info.Protect, PAGE_READONLY);
#elif defined(__linux__)
    FILE *maps = fopen("/proc/self/maps", "r");
    if (maps) {
        char line[512];
        int ok = 0;
        while (fgets(line, sizeof(line), maps)) {
            char *dash, *end;
            unsigned long lo = strtoul(line, &dash, 16);
            if (dash == line || *dash != '-')
                continue;
            unsigned long hi = strtoul(dash + 1, &end, 16);
            if (end != dash + 1 && *end == ' ' && lo <= (uintptr_t)p && (uintptr_t)p < hi) {
                ok = end[1] == 'r' && end[2] == '-';
                break;
            }
        }
        fclose(maps);
        RUN_ASSERT(ok);
    }
#endif
    run_vmem_protect(p, size, RUN_VMEM_READWRITE);
    p[0] = 43;
    RUN_ASSERT_EQ(p[0], 43);
    run_vmem_free(p, size);
}

static void test_vmem_page_size(void) {
    size_t ps = run_vmem_page_size();
    RUN_ASSERT(ps > 0);
    RUN_ASSERT(ps >= 4096); /* Most systems use at least 4KB pages */
}

static void test_vmem_large_alloc(void) {
    size_t size = (size_t)1024 * 1024;
    void *p = run_vmem_alloc(size);
    RUN_ASSERT(p != NULL);
    /* Write first and last byte */
    ((char *)p)[0] = 1;
    ((char *)p)[size - 1] = 2;
    RUN_ASSERT(((char *)p)[0] == 1);
    RUN_ASSERT(((char *)p)[size - 1] == 2);
    run_vmem_free(p, size);
}

void run_test_vmem(void) {
    TEST_SUITE("run_vmem");
    RUN_TEST(test_vmem_alloc_free);
    RUN_TEST(test_vmem_reserve_protect);
    RUN_TEST(test_vmem_page_size);
    RUN_TEST(test_vmem_read_only);
    RUN_TEST(test_vmem_large_alloc);
}
