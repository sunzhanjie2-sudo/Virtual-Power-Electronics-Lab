#include "pcs_current.h"
#include "pcs_settings.h"
#include <errno.h>
#include <inttypes.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int get_integer(char **cursor, int64_t *out, char separator)
{
    char *end;
    errno = 0;
    intmax_t value = strtoimax(*cursor, &end, 10);
    if (end == *cursor || errno != 0 || *end != separator ||
        value < INT64_MIN || value > INT64_MAX) return 0;
    *out = (int64_t)value;
    *cursor = end + (separator != '\0');
    return 1;
}

static int get_real(char **cursor, double *out)
{
    char *end;
    double value = strtod(*cursor, &end);
    if (end == *cursor || *end != ',' || !isfinite(value)) return 0;
    *out = value;
    *cursor = end + 1;
    return 1;
}

int main(int argc, char **argv)
{
    int64_t tolerance = 0;
    if (argc != 2 && argc != 3) {
        fputs("Usage: replay vectors.csv [max_error_counts]\n", stderr);
        return 2;
    }
    if (argc == 3) {
        char *arg = argv[2];
        if (!get_integer(&arg, &tolerance, '\0') || tolerance < 0) return 2;
    }
    FILE *input = fopen(argv[1], "r");
    if (!input) { perror(argv[1]); return 2; }
    char line[512];
    int rows = 0, mismatches = 0, max_error = 0, malformed = 0;
    double sum_squared = 0;
    pcs_current_state state;
    pcs_current_reset(&state);
    if (!fgets(line, sizeof line, input)) malformed = 1;
    if (!malformed) {
        line[strcspn(line, "\r\n")] = 0;
        malformed = strcmp(line, PCS_VECTOR_HEADER) != 0;
    }
    while (!malformed && fgets(line, sizeof line, input)) {
        int64_t index, code, expected, capture, ready, finish, load;
        double reference, prediction, feedforward;
        int32_t result;
        char *p = line;
        line[strcspn(line, "\r\n")] = 0;
        if (++rows > PCS_VECTOR_COUNT ||
            !get_integer(&p, &index, ',') || !get_integer(&p, &code, ',') ||
            !get_real(&p, &reference) || !get_real(&p, &prediction) || !get_real(&p, &feedforward) ||
            !get_integer(&p, &expected, ',') || !get_integer(&p, &capture, ',') ||
            !get_integer(&p, &ready, ',') || !get_integer(&p, &finish, ',') ||
            !get_integer(&p, &load, '\0') || index != rows || code < 0 || code > PCS_ADC_MAX_CODE ||
            expected < -PCS_COMPARE_LIMIT || expected > PCS_COMPARE_LIMIT ||
            capture < 0 || ready < capture || finish < ready || (load != -1 && load <= finish) ||
            !pcs_current_step(&state, (uint32_t)code, (pcs_real_t)reference,
                              (pcs_real_t)prediction, (pcs_real_t)feedforward, &result)) {
            malformed = 1;
            break;
        }
        int error = abs((int)(result - expected));
        mismatches += error != 0;
        if (error > max_error) max_error = error;
        sum_squared += (double)error * error;
    }
    malformed |= ferror(input) || rows != PCS_VECTOR_COUNT;
    fclose(input);
    if (malformed || !rows) {
        fprintf(stderr, "Invalid or incomplete vectors at row %d\n", rows);
        return 2;
    }
    printf("{\"rows\":%d,\"mismatches\":%d,\"max_error_counts\":%d,\"rms_error_counts\":%.9g}\n",
           rows, mismatches, max_error, sqrt(sum_squared / rows));
    return max_error > tolerance ? 1 : 0;
}
