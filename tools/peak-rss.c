/* Keep the measuring parent small: fork RSS may be carried across exec. */
#define _DEFAULT_SOURCE
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/resource.h>
#include <sys/wait.h>
#include <unistd.h>

static void cap(int which, rlim_t amount) {
    const struct rlimit limit = {amount, amount};
    if (setrlimit(which, &limit) != 0) {
        perror("setrlimit");
        _exit(125);
    }
}

static unsigned long long decimal(const char *text) {
    char *end;
    errno = 0;
    const unsigned long long number = strtoull(text, &end, 10);
    if (errno || end == text || *end || !number || text[0] == '-') exit(125);
    return number;
}

int main(int argc, char **argv) {
    if (argc < 4) return 125;
    const rlim_t memory = (rlim_t)decimal(argv[1]);
    const rlim_t seconds = (rlim_t)decimal(argv[2]);
    struct rusage parent, usage;
    if (getrusage(RUSAGE_SELF, &parent) != 0) return 125;
    const pid_t child = fork();
    if (child < 0) {
        perror("fork");
        return 125;
    }
    if (child == 0) {
        cap(RLIMIT_AS, memory);
        cap(RLIMIT_CPU, seconds);
        cap(RLIMIT_CORE, 0);
        if (dup2(STDERR_FILENO, STDOUT_FILENO) < 0) _exit(125);
        execvp(argv[3], &argv[3]);
        perror("execvp");
        _exit(125);
    }
    int status;
    pid_t done;
    do { done = wait4(child, &status, 0, &usage); } while (done < 0 && errno == EINTR);
    if (done != child) {
        perror("wait4");
        return 125;
    }
    const int code = WIFEXITED(status) ? WEXITSTATUS(status) : -WTERMSIG(status);
    const double user = usage.ru_utime.tv_sec + usage.ru_utime.tv_usec / 1000000.0;
    const double system = usage.ru_stime.tv_sec + usage.ru_stime.tv_usec / 1000000.0;
    printf("%d %ld %.9f %ld\n", code, usage.ru_maxrss * 1024, user + system, parent.ru_maxrss * 1024);
    return 0;
}
