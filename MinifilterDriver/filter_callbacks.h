#ifndef _FILTER_CALLBACKS_H_
#define _FILTER_CALLBACKS_H_

#include <fltKernel.h>

#define FILTER_POOL_TAG 'RTLF'

// mảng đăng ký 4 cặp Pre/Post Callback (CREATE, READ, WRITE, SET_INFORMATION)

extern CONST FLT_OPERATION_REGISTRATION Callbacks[];
#endif