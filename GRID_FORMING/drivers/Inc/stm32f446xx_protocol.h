/*
 * stm32f446xx_protocol.h
 *
 *  Created on: Nov 14, 2025
 *      Author: jtlopez
 */

#ifndef INC_STM32F446XX_PROTOCOL_H_
#define INC_STM32F446XX_PROTOCOL_H_

#include "stm32f446xx.h"

/*
 *		APIs
 *
 */

void ProtocolInit(USART_RegDef_t *pUSARTx, GPIO_RegDef_t *pGPIOx_TX, GPIO_RegDef_t *pGPIOx_RX , uint8_t Pin_TX, uint8_t Pin_RX, uint8_t *Buffer_heartbeat);

void Protocol_TIMInit(TIM_RegDef_t *pTIMx);

void Protocol_Start(void);

void Protocol_HeartBeat(void);

void Protocol_HeartBeat_EN(void);

uint8_t Protocol_ADCCalibrationPending(void);
void Protocol_ADCCalibration(const float scales[4], const float offsets[4]);

/* Called by the sampling interrupt. A full buffer drops the oldest sample. */
void Protocol_QueueTelemetry(const uint16_t adc_values[4], float elapsed_time);
void Protocol_ClearTelemetry(void);
void Protocol_Telemetry(void);

__weak void executeCommand(uint8_t command);

void Protocol_TIMx_IRQHandling(void);

void Protocol_DMAx_TX_IRQHandling(void);

void Protocol_DMAx_RX_IRQHandling(void);

#endif /* INC_STM32F446XX_PROTOCOL_H_ */
