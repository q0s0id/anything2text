/* Test encoder for tools/crosscheck_jpeg_arith.py: raw interleaved 8-bit pixels on stdin -> arithmetic-coded JPEG
 * (libjpeg-turbo) on stdout, with the DAC conditioning parameters cjpeg has no options for.
 * Build: gcc -O2 -o arithjpeg_enc tools/arithjpeg_enc.c -ljpeg
 * Usage: arithjpeg_enc W H NCOMP QUALITY PROGRESSIVE RESTART_BLOCKS H0 V0 DC_L DC_U AC_K [ARITH]  */
#include <stdio.h>
#include <stdlib.h>
#include <jpeglib.h>

int main(int argc, char **argv)
{
  if (argc < 12) { fprintf(stderr, "usage\n"); return 2; }
  int w = atoi(argv[1]), h = atoi(argv[2]), nc = atoi(argv[3]), q = atoi(argv[4]), prog = atoi(argv[5]);
  int rst = atoi(argv[6]), h0 = atoi(argv[7]), v0 = atoi(argv[8]);
  int dl = atoi(argv[9]), du = atoi(argv[10]), ak = atoi(argv[11]), arith = argc > 12 ? atoi(argv[12]) : 1;
  size_t n = (size_t)w * h * nc;
  unsigned char *px = malloc(n);
  if (fread(px, 1, n, stdin) != n) { fprintf(stderr, "short input\n"); return 2; }
  struct jpeg_compress_struct c;
  struct jpeg_error_mgr e;
  c.err = jpeg_std_error(&e);
  jpeg_create_compress(&c);
  jpeg_stdio_dest(&c, stdout);
  c.image_width = w; c.image_height = h; c.input_components = nc;
  c.in_color_space = nc == 1 ? JCS_GRAYSCALE : nc == 3 ? JCS_RGB : JCS_CMYK;
  jpeg_set_defaults(&c);
  jpeg_set_quality(&c, q, TRUE);
  c.arith_code = arith;
  c.restart_interval = rst;
  c.comp_info[0].h_samp_factor = h0; c.comp_info[0].v_samp_factor = v0;
  for (int i = 1; i < c.num_components; i++) c.comp_info[i].h_samp_factor = c.comp_info[i].v_samp_factor = 1;
  for (int i = 0; i < NUM_ARITH_TBLS; i++) { c.arith_dc_L[i] = dl; c.arith_dc_U[i] = du; c.arith_ac_K[i] = ak; }
  if (prog) jpeg_simple_progression(&c);
  jpeg_start_compress(&c, TRUE);
  while (c.next_scanline < c.image_height) {
    JSAMPROW row = px + (size_t)c.next_scanline * w * nc;
    jpeg_write_scanlines(&c, &row, 1);
  }
  jpeg_finish_compress(&c);
  jpeg_destroy_compress(&c);
  return 0;
}
